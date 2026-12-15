"""Guild-to-guild migration helpers (emojis, embeds with ID remapping & branding, ticket settings)."""
import asyncio
import re
from typing import Optional

import discord
from discord import app_commands

import ticket
from common import SERVER_EMOJIS, StudioEmbed


ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]+:(\d+)>")


def normalize_name(name: str) -> str:
    return (name or "").strip().lower()


def build_id_maps(source_guild, dest_guild) -> dict:
    """Map source role, channel, and emoji IDs to matching destination objects by name."""
    dest_roles = {
        normalize_name(role.name): role.id
        for role in getattr(dest_guild, "roles", [])
        if not getattr(role, "is_default", lambda: False)()
    }
    role_map = {}
    for role in getattr(source_guild, "roles", []):
        if getattr(role, "is_default", lambda: False)():
            continue
        mapped = dest_roles.get(normalize_name(role.name))
        if mapped:
            role_map[role.id] = mapped

    dest_channels = {
        normalize_name(channel.name): channel.id
        for channel in getattr(dest_guild, "channels", [])
    }
    channel_map = {}
    for channel in getattr(source_guild, "channels", []):
        mapped = dest_channels.get(normalize_name(channel.name))
        if mapped:
            channel_map[channel.id] = mapped

    dest_emojis = {
        normalize_name(emoji.name): str(emoji)
        for emoji in getattr(dest_guild, "emojis", [])
    }
    emoji_map = {}
    for emoji in getattr(source_guild, "emojis", []):
        mapped = dest_emojis.get(normalize_name(emoji.name))
        if mapped:
            emoji_map[emoji.id] = mapped

    return {"roles": role_map, "channels": channel_map, "emojis": emoji_map}


def remap_text(text: Optional[str], id_maps: dict) -> Optional[str]:
    """Replace source role mentions, channel mentions, and custom emojis with destination equivalents."""
    if not text:
        return text

    role_map = id_maps.get("roles", {})
    channel_map = id_maps.get("channels", {})
    emoji_map = id_maps.get("emojis", {})

    def replace_role(match):
        new_id = role_map.get(int(match.group(1)))
        return f"<@&{new_id}>" if new_id else match.group(0)

    def replace_channel(match):
        new_id = channel_map.get(int(match.group(1)))
        return f"<#{new_id}>" if new_id else match.group(0)

    def replace_emoji(match):
        mapped = emoji_map.get(int(match.group(1)))
        return mapped if mapped else match.group(0)

    result = ROLE_MENTION_RE.sub(replace_role, text)
    result = CHANNEL_MENTION_RE.sub(replace_channel, result)
    result = CUSTOM_EMOJI_RE.sub(replace_emoji, result)
    return result


def clone_embed_for_guild(source_embed: discord.Embed, dest_guild_id: int, id_maps: dict) -> StudioEmbed:
    """Clone a Discord embed into a StudioEmbed scoped to dest_guild_id with remapped IDs."""
    cloned = StudioEmbed(
        guild_id=dest_guild_id,
        title=remap_text(source_embed.title, id_maps) if source_embed.title else None,
        description=remap_text(source_embed.description, id_maps) if source_embed.description else None,
        color=source_embed.color,
        url=source_embed.url,
        timestamp=source_embed.timestamp,
    )

    if source_embed.image and source_embed.image.url:
        cloned.set_image(url=source_embed.image.url)
    if source_embed.thumbnail and source_embed.thumbnail.url:
        cloned.set_thumbnail(url=source_embed.thumbnail.url)
    if source_embed.author and source_embed.author.name:
        cloned.set_author(
            name=remap_text(source_embed.author.name, id_maps),
            url=source_embed.author.url,
            icon_url=source_embed.author.icon_url,
        )

    for field in source_embed.fields:
        cloned.add_field(
            name=remap_text(field.name, id_maps),
            value=remap_text(field.value, id_maps),
            inline=field.inline,
        )

    return cloned


def match_text_channels(source_guild, dest_guild) -> list:
    """Return (source_channel, dest_channel) pairs matching by normalized channel name."""
    dest_by_name = {}
    for channel in getattr(dest_guild, "text_channels", []):
        key = normalize_name(channel.name)
        if key not in dest_by_name:
            dest_by_name[key] = channel

    pairs = []
    for channel in getattr(source_guild, "text_channels", []):
        target = dest_by_name.get(normalize_name(channel.name))
        if target is not None:
            pairs.append((channel, target))
    return pairs


def _resolve_source_channel(source_guild, query: str):
    cleaned = query.strip()
    if cleaned.isdigit():
        return source_guild.get_channel(int(cleaned))
    normalized = normalize_name(cleaned.lstrip("#"))
    for channel in getattr(source_guild, "text_channels", []):
        if normalize_name(channel.name) == normalized:
            return channel
    return None


def _is_admin_in_guild(guild, user_id: int) -> bool:
    if guild is None:
        return False
    if getattr(guild, "owner_id", None) == user_id:
        return True
    member = guild.get_member(user_id)
    return bool(member and member.guild_permissions.administrator)


def setup(bot):
    group = app_commands.Group(
        name="migrar",
        description="Migra emojis, embeds y configuración desde otro servidor donde esté el bot",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    def _validate_source_guild(interaction: discord.Interaction, servidor_origen_id: str):
        if not (
            interaction.guild is not None
            and isinstance(interaction.user, discord.Member)
            and interaction.user.guild_permissions.administrator
        ):
            raise ValueError("Solo administradores del servidor pueden ejecutar comandos de migración.")

        raw_id = servidor_origen_id.strip()
        if not raw_id.isdigit():
            raise ValueError("El `servidor_origen_id` debe ser un ID numérico válido de Discord.")

        source_guild = bot.get_guild(int(raw_id))
        if source_guild is None:
            raise ValueError(
                "No encontré ese servidor origen. Asegúrate de que el bot esté dentro de ambos servidores."
            )
        if source_guild.id == interaction.guild_id:
            raise ValueError("El servidor origen y el servidor destino no pueden ser el mismo.")
        if not _is_admin_in_guild(source_guild, interaction.user.id):
            raise ValueError("También debes ser administrador en el servidor origen para migrar su contenido.")
        return source_guild

    @group.command(name="emojis", description="Copia los emojis personalizados del servidor origen a este servidor")
    @app_commands.describe(servidor_origen_id="ID del servidor antiguo (origen) desde donde copiar los emojis")
    async def migrar_emojis(interaction: discord.Interaction, servidor_origen_id: str):
        try:
            source_guild = _validate_source_guild(interaction, servidor_origen_id)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dest_guild = interaction.guild
        await interaction.response.defer(ephemeral=True)

        existing_names = {normalize_name(e.name) for e in dest_guild.emojis}
        static_count = sum(1 for e in dest_guild.emojis if not e.animated)
        animated_count = sum(1 for e in dest_guild.emojis if e.animated)
        limit = getattr(dest_guild, "emoji_limit", 50)

        copied = 0
        skipped = 0
        limit_reached = 0
        failed = 0

        for emoji in source_guild.emojis:
            if normalize_name(emoji.name) in existing_names:
                skipped += 1
                continue
            if emoji.animated and animated_count >= limit:
                limit_reached += 1
                continue
            if not emoji.animated and static_count >= limit:
                limit_reached += 1
                continue

            try:
                image_bytes = await emoji.read()
                await dest_guild.create_custom_emoji(
                    name=emoji.name,
                    image=image_bytes,
                    reason=f"Migrado desde {source_guild.name} por {interaction.user}",
                )
                existing_names.add(normalize_name(emoji.name))
                if emoji.animated:
                    animated_count += 1
                else:
                    static_count += 1
                copied += 1
                await asyncio.sleep(0.4)
            except discord.HTTPException:
                failed += 1

        embed = StudioEmbed(
            guild_id=dest_guild.id,
            title=f"{SERVER_EMOJIS['check']} Migración de Emojis Completada",
            description=(
                f"Origen: **{source_guild.name}** → Destino: **{dest_guild.name}**\n\n"
                f"• **Copiados:** {copied}\n"
                f"• **Ya existían (omitidos):** {skipped}\n"
                f"• **Sin espacio disponible (límite {limit}):** {limit_reached}\n"
                f"• **Errores:** {failed}"
            ),
            color=0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(
        name="embeds",
        description="Migra embeds del servidor origen a este servidor con el nuevo nombre, footer, logo e IDs",
    )
    @app_commands.describe(
        servidor_origen_id="ID del servidor antiguo (origen)",
        canal_origen="Opcional: ID o nombre de un canal específico en el servidor origen",
        canal_destino="Opcional: canal destino en este servidor (requiere canal_origen)",
        vista_previa="Si es True, solo muestra qué canales y embeds se migrarían sin enviar nada",
        incluir_con_botones="Si es True, también copia embeds de mensajes que tenían botones (sin botones)",
        limite_mensajes="Mensajes recientes a revisar por canal (por defecto 50, máx. 200)",
    )
    async def migrar_embeds(
        interaction: discord.Interaction,
        servidor_origen_id: str,
        canal_origen: Optional[str] = None,
        canal_destino: Optional[discord.TextChannel] = None,
        vista_previa: bool = False,
        incluir_con_botones: bool = False,
        limite_mensajes: app_commands.Range[int, 1, 200] = 50,
    ):
        try:
            source_guild = _validate_source_guild(interaction, servidor_origen_id)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dest_guild = interaction.guild
        if canal_origen:
            src_ch = _resolve_source_channel(source_guild, canal_origen)
            if src_ch is None or not isinstance(src_ch, discord.TextChannel):
                await interaction.response.send_message(
                    "❌ No encontré ese canal de texto en el servidor origen.",
                    ephemeral=True,
                )
                return
            dst_ch = canal_destino
            if dst_ch is None:
                for ch in dest_guild.text_channels:
                    if normalize_name(ch.name) == normalize_name(src_ch.name):
                        dst_ch = ch
                        break
            if dst_ch is None:
                await interaction.response.send_message(
                    "❌ No encontré un canal con el mismo nombre aquí. Indica `canal_destino` explícitamente.",
                    ephemeral=True,
                )
                return
            pairs = [(src_ch, dst_ch)]
        else:
            pairs = match_text_channels(source_guild, dest_guild)

        if not pairs:
            await interaction.response.send_message(
                "❌ No se encontraron canales de texto con el mismo nombre entre ambos servidores.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        id_maps = build_id_maps(source_guild, dest_guild)

        migrated_embeds = 0
        skipped_interactive = 0
        channel_summaries = []

        for src_ch, dst_ch in pairs:
            to_send = []
            try:
                async for message in src_ch.history(limit=limite_mensajes, oldest_first=True):
                    if not message.embeds:
                        continue
                    if not message.author.bot:
                        continue
                    if message.components and not incluir_con_botones:
                        skipped_interactive += len(message.embeds)
                        continue
                    for src_embed in message.embeds:
                        to_send.append(clone_embed_for_guild(src_embed, dest_guild.id, id_maps))
            except discord.Forbidden:
                channel_summaries.append(f"• `#{src_ch.name}` → Sin permiso de lectura en origen")
                continue

            if not to_send:
                continue

            if vista_previa:
                migrated_embeds += len(to_send)
                channel_summaries.append(f"• `#{src_ch.name}` → {dst_ch.mention}: **{len(to_send)}** embed(s)")
                continue

            sent_here = 0
            try:
                for cloned in to_send:
                    await dst_ch.send(embed=cloned, allowed_mentions=discord.AllowedMentions.none())
                    sent_here += 1
                    await asyncio.sleep(0.35)
            except discord.HTTPException:
                channel_summaries.append(
                    f"• `#{src_ch.name}` → {dst_ch.mention}: **{sent_here}/{len(to_send)}** enviados (error de permisos/API)"
                )
                migrated_embeds += sent_here
                continue

            migrated_embeds += sent_here
            channel_summaries.append(f"• `#{src_ch.name}` → {dst_ch.mention}: **{sent_here}** embed(s) migrados")

        header = "Vista Previa de Migración de Embeds" if vista_previa else "Migración de Embeds Completada"
        details = "\n".join(channel_summaries[:20]) if channel_summaries else "No se encontraron embeds del bot en los canales coincidentes."
        if len(channel_summaries) > 20:
            details += f"\n... y {len(channel_summaries) - 20} canal(es) más."

        note = ""
        if skipped_interactive:
            note = (
                f"\n\nℹ️ Se omitieron **{skipped_interactive}** embed(s) con botones interactivos "
                "(tickets, verificación, sugerencias, whitelist) para que los publiques con sus comandos nativos y queden funcionales."
            )

        embed = StudioEmbed(
            guild_id=dest_guild.id,
            title=f"{SERVER_EMOJIS['check']} {header}",
            description=(
                f"Origen: **{source_guild.name}** → Destino: **{dest_guild.name}**\n"
                f"Roles mapeados: **{len(id_maps['roles'])}** · Canales mapeados: **{len(id_maps['channels'])}** · Emojis mapeados: **{len(id_maps['emojis'])}**\n\n"
                f"{details}{note}"
            ),
            color=0x3498DB if vista_previa else 0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(
        name="ajustes_tickets",
        description="Mapea automáticamente la categoría y rol de soporte de tickets por nombre desde el servidor origen",
    )
    @app_commands.describe(servidor_origen_id="ID del servidor antiguo (origen)")
    async def migrar_ajustes_tickets(interaction: discord.Interaction, servidor_origen_id: str):
        try:
            source_guild = _validate_source_guild(interaction, servidor_origen_id)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dest_guild = interaction.guild
        source_cfg = ticket.get_guild_ticket_settings(source_guild.id)
        id_maps = build_id_maps(source_guild, dest_guild)

        new_cat_id = id_maps["channels"].get(source_cfg["ticket_category_id"]) if source_cfg["ticket_category_id"] else None
        new_role_id = id_maps["roles"].get(source_cfg["support_role_id"]) if source_cfg["support_role_id"] else None
        new_tr_id = id_maps["channels"].get(source_cfg["transcript_channel_id"]) if source_cfg["transcript_channel_id"] else None

        if not (new_cat_id or new_role_id or new_tr_id):
            await interaction.response.send_message(
                "❌ No pude emparejar automáticamente la categoría ni el rol de soporte por nombre. "
                "Puedes configurarlos manualmente con `/ticket servidor`.",
                ephemeral=True,
            )
            return

        updated = ticket.set_guild_ticket_settings(
            dest_guild.id,
            ticket_category_id=new_cat_id,
            support_role_id=new_role_id,
            transcript_channel_id=new_tr_id,
        )
        cat_str = f"<#{updated['ticket_category_id']}>" if updated["ticket_category_id"] else "Sin coincidencia"
        role_str = f"<@&{updated['support_role_id']}>" if updated["support_role_id"] else "Sin coincidencia"
        tr_str = f"<#{updated['transcript_channel_id']}>" if updated["transcript_channel_id"] else "Sin coincidencia"
        embed = StudioEmbed(
            guild_id=dest_guild.id,
            title=f"{SERVER_EMOJIS['check']} Ajustes de Tickets Migrados",
            description=(
                f"Configuración aplicada para **{dest_guild.name}**:\n\n"
                f"• **Categoría:** {cat_str}\n"
                f"• **Rol soporte:** {role_str}\n"
                f"• **Transcripts:** {tr_str}"
            ),
            color=0x2ECC71,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    bot.tree.add_command(group)
