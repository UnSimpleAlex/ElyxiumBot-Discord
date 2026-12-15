"""Guild-to-guild migration helpers (emojis, embeds, interactive panels, ticket settings, banners)."""
import asyncio
import io
import re
import unicodedata
from typing import Optional

import discord
from discord import app_commands

import bot_profile
import creators
import suggestions
import ticket
import verificacion
import whitelist
from common import SERVER_EMOJIS, StudioEmbed, current_guild_id, set_guild_banner, write_json


ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]+:(\d+)>")


def normalize_name(name: str) -> str:
    return (name or "").strip().lower()


def strip_decorations(name: str) -> str:
    """Normalize channel/role names ignoring emojis, accents, and decorative separators."""
    decomposed = unicodedata.normalize("NFKD", str(name or ""))
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-zA-Z0-9]+", " ", without_accents).strip().lower()


def _build_lookup(items, key_fn):
    exact = {}
    fuzzy = {}
    for item in items:
        raw_name = key_fn(item)
        exact_key = normalize_name(raw_name)
        if exact_key and exact_key not in exact:
            exact[exact_key] = item
        fuzzy_key = strip_decorations(raw_name)
        if fuzzy_key and fuzzy_key not in fuzzy:
            fuzzy[fuzzy_key] = item
    return exact, fuzzy


def _find_match(name: str, exact: dict, fuzzy: dict):
    found = exact.get(normalize_name(name))
    if found is not None:
        return found
    fuzzy_key = strip_decorations(name)
    if fuzzy_key:
        return fuzzy.get(fuzzy_key)
    return None


def build_id_maps(source_guild, dest_guild) -> dict:
    """Map source role, channel, and emoji IDs to matching destination objects by name."""
    dest_roles = [
        role for role in getattr(dest_guild, "roles", [])
        if not getattr(role, "is_default", lambda: False)()
    ]
    exact_roles, fuzzy_roles = _build_lookup(dest_roles, lambda r: r.name)
    role_map = {}
    for role in getattr(source_guild, "roles", []):
        if getattr(role, "is_default", lambda: False)():
            continue
        matched = _find_match(role.name, exact_roles, fuzzy_roles)
        if matched is not None:
            role_map[role.id] = matched.id

    dest_channels = list(getattr(dest_guild, "channels", []))
    exact_channels, fuzzy_channels = _build_lookup(dest_channels, lambda c: c.name)
    channel_map = {}
    for channel in getattr(source_guild, "channels", []):
        matched = _find_match(channel.name, exact_channels, fuzzy_channels)
        if matched is not None:
            channel_map[channel.id] = matched.id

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
    """Return (source_channel, dest_channel) pairs matching by exact or decoration-stripped name."""
    exact, fuzzy = _build_lookup(getattr(dest_guild, "text_channels", []), lambda c: c.name)
    pairs = []
    used_dest_ids = set()
    for channel in getattr(source_guild, "text_channels", []):
        target = _find_match(channel.name, exact, fuzzy)
        if target is not None and target.id not in used_dest_ids:
            pairs.append((channel, target))
            used_dest_ids.add(target.id)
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


def _extract_component_custom_ids(message) -> list:
    ids = []
    for row in getattr(message, "components", []) or []:
        for child in getattr(row, "children", []) or []:
            cid = getattr(child, "custom_id", None)
            if cid:
                ids.append(cid)
    return ids


MIME_TO_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}


def build_updated_banner_embeds(embeds: list, attachment_filename: str, guild_id: int) -> list:
    """Clone existing message embeds and replace the main embed's image with the uploaded attachment."""
    updated = []
    target_index = len(embeds) - 1
    for idx, src in enumerate(embeds):
        cloned = discord.Embed.from_dict(src.to_dict())
        if idx == target_index:
            cloned.set_image(url=f"attachment://{attachment_filename}")
        updated.append(cloned)
    return updated


async def _channel_has_component(channel, prefix: str) -> bool:
    try:
        async for msg in channel.history(limit=25):
            if not msg.author.bot or not msg.components:
                continue
            for cid in _extract_component_custom_ids(msg):
                if cid == prefix or cid.startswith(prefix):
                    return True
    except discord.HTTPException:
        return False
    return False


async def _channel_has_bot_embeds(channel) -> bool:
    try:
        async for msg in channel.history(limit=25):
            if msg.author.bot and msg.embeds and not msg.components:
                return True
    except discord.HTTPException:
        return False
    return False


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

    @group.command(
        name="paneles",
        description="Migra paneles interactivos (tickets, verificación, sugerencias, whitelist y creadores)",
    )
    @app_commands.describe(servidor_origen_id="ID del servidor antiguo (origen)")
    async def migrar_paneles(interaction: discord.Interaction, servidor_origen_id: str):
        try:
            source_guild = _validate_source_guild(interaction, servidor_origen_id)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dest_guild = interaction.guild
        await interaction.response.defer(ephemeral=True)

        id_maps = build_id_maps(source_guild, dest_guild)
        pairs = match_text_channels(source_guild, dest_guild)
        results = []

        # Detect where interactive ticket & verification panels live in source_guild
        ticket_dest_channel = None
        verify_dest_channel = None
        detected_verify_custom_id = None

        for src_ch, dst_ch in pairs:
            if ticket_dest_channel and verify_dest_channel:
                break
            try:
                async for msg in src_ch.history(limit=30):
                    if not msg.author.bot or not msg.components:
                        continue
                    cids = _extract_component_custom_ids(msg)
                    if not ticket_dest_channel and "ticket_category_select" in cids:
                        ticket_dest_channel = dst_ch
                    if not verify_dest_channel:
                        for cid in cids:
                            if cid.startswith("verify_button_"):
                                verify_dest_channel = dst_ch
                                detected_verify_custom_id = cid
                                break
            except discord.Forbidden:
                continue

        token = current_guild_id.set(dest_guild.id)
        try:
            # 1. Tickets (settings + live panel)
            src_ticket_cfg = ticket.get_guild_ticket_settings(source_guild.id)
            new_cat = id_maps["channels"].get(src_ticket_cfg["ticket_category_id"]) if src_ticket_cfg["ticket_category_id"] else None
            new_sup = id_maps["roles"].get(src_ticket_cfg["support_role_id"]) if src_ticket_cfg["support_role_id"] else None
            new_tr = id_maps["channels"].get(src_ticket_cfg["transcript_channel_id"]) if src_ticket_cfg["transcript_channel_id"] else None
            if new_cat or new_sup or new_tr:
                ticket.set_guild_ticket_settings(
                    dest_guild.id,
                    ticket_category_id=new_cat,
                    support_role_id=new_sup,
                    transcript_channel_id=new_tr,
                )

            if ticket_dest_channel and ticket.ticket_configs:
                config_id = "ticket_1" if "ticket_1" in ticket.ticket_configs else next(iter(ticket.ticket_configs))
                builder = ticket.ticket_configs[config_id]
                try:
                    t_embed = builder.to_embed()
                    t_view = ticket.TicketSelectView()
                    await ticket_dest_channel.send(embed=t_embed, view=t_view)
                    results.append(f"• **Tickets:** ✅ Panel publicado en {ticket_dest_channel.mention}")
                except Exception as exc:
                    results.append(f"• **Tickets:** ❌ Error al publicar ({exc})")
            else:
                results.append("• **Tickets:** ⚠️ No se detectó canal coincidente con panel de tickets (usa `/ticket_enviar`)")

            # 2. Verificación (role remap + dedicated guild verification_id + live panel)
            ver_custom_id = detected_verify_custom_id
            if not ver_custom_id:
                for cid, cfg in verificacion.verification_roles.items():
                    if isinstance(cfg, dict) and cfg.get("role_id") in id_maps["roles"]:
                        ver_custom_id = cid
                        break
            if ver_custom_id and ver_custom_id in verificacion.verification_roles:
                src_vcfg = verificacion.verification_roles[ver_custom_id]
                src_role_id = src_vcfg.get("role_id") if isinstance(src_vcfg, dict) else int(src_vcfg)
                use_captcha = src_vcfg.get("use_captcha", True) if isinstance(src_vcfg, dict) else True
                dest_role_id = id_maps["roles"].get(int(src_role_id))
                if not verify_dest_channel and isinstance(src_vcfg, dict) and src_vcfg.get("channel_id"):
                    mapped_ch_id = id_maps["channels"].get(int(src_vcfg["channel_id"]))
                    if mapped_ch_id:
                        verify_dest_channel = dest_guild.get_channel(mapped_ch_id)

                src_ver_id = ver_custom_id.replace("verify_button_", "", 1)
                if dest_role_id and verify_dest_channel:
                    dest_ver_id = f"verification_{dest_guild.id}"
                    dest_custom_id = f"verify_button_{dest_ver_id}"
                    template = (
                        verificacion.verification_embeds.get(src_ver_id)
                        or next(iter(verificacion.verification_embeds.values()), None)
                    )
                    if template:
                        verificacion.verification_embeds[dest_ver_id] = dict(template)
                        verificacion.save_verification_embeds()
                    btn_emoji = verificacion.get_verification_button_emoji(src_ver_id)
                    verificacion.verification_buttons[dest_ver_id] = {"emoji": btn_emoji}
                    verificacion.save_verification_buttons()
                    verificacion.verification_roles[dest_custom_id] = {
                        "role_id": int(dest_role_id),
                        "use_captcha": bool(use_captcha),
                        "channel_id": verify_dest_channel.id,
                    }
                    verificacion.save_verification_roles()

                    v_builder = verificacion.EmbedBuilder().from_dict(verificacion.verification_embeds.get(dest_ver_id, {}))
                    v_embed = v_builder.to_embed()
                    v_view = verificacion.VerificationView(int(dest_role_id), dest_custom_id, bool(use_captcha), btn_emoji)
                    bot.add_view(v_view)
                    try:
                        sent = await verify_dest_channel.send(embed=v_embed, view=v_view)
                        verificacion.verification_roles[dest_custom_id]["message_id"] = sent.id
                        verificacion.save_verification_roles()
                        results.append(
                            f"• **Verificación:** ✅ Panel publicado en {verify_dest_channel.mention} (rol <@&{dest_role_id}>)"
                        )
                    except Exception as exc:
                        results.append(f"• **Verificación:** ❌ Error al publicar ({exc})")
                else:
                    results.append(
                        "• **Verificación:** ⚠️ Faltó coincidencia de rol o canal por nombre (usa `/verificacion_setup`)"
                    )
            else:
                results.append("• **Verificación:** ⚠️ No se encontró configuración origen (usa `/verificacion_setup`)")

            # 3. Sugerencias
            sug_service = getattr(bot, "suggestions", None)
            src_sug = sug_service.config.get(str(source_guild.id)) if sug_service else None
            if sug_service and src_sug and src_sug.get("enabled"):
                pub_ch = id_maps["channels"].get(src_sug.get("public_channel_id"))
                stf_ch = id_maps["channels"].get(src_sug.get("staff_channel_id"))
                rev_role = id_maps["roles"].get(src_sug.get("review_role_id"))
                cmd_role = id_maps["roles"].get(src_sug.get("command_role_id")) if src_sug.get("command_role_id") else None
                if pub_ch and stf_ch and rev_role:
                    new_sug = {
                        "enabled": True,
                        "public_channel_id": pub_ch,
                        "staff_channel_id": stf_ch,
                        "review_role_id": rev_role,
                    }
                    if cmd_role:
                        new_sug["command_role_id"] = cmd_role
                    try:
                        async with sug_service.lock:
                            sug_service.config[str(dest_guild.id)] = new_sug
                            write_json(suggestions.CONFIG_FILE, sug_service.config)
                            await sug_service.move_panel(dest_guild.id)
                        results.append(f"• **Sugerencias:** ✅ Panel publicado en <#{pub_ch}> (staff: <#{stf_ch}>)")
                    except Exception as exc:
                        results.append(f"• **Sugerencias:** ❌ Error al publicar ({exc})")
                else:
                    results.append("• **Sugerencias:** ⚠️ No coincidieron canal público/staff o rol de revisión")
            else:
                results.append("• **Sugerencias:** ℹ️ No estaba activo en el servidor origen")

            # 4. Whitelist
            wl_service = getattr(bot, "whitelist", None)
            src_wl = wl_service.config.get(str(source_guild.id)) if wl_service else None
            if wl_service and src_wl and src_wl.get("enabled"):
                wl_ch = id_maps["channels"].get(src_wl.get("channel_id"))
                if wl_ch:
                    try:
                        async with wl_service.lock:
                            wl_service.config[str(dest_guild.id)] = {
                                "enabled": True,
                                "channel_id": wl_ch,
                                "page": 0,
                            }
                            write_json(whitelist.CONFIG_FILE, wl_service.config)
                            await wl_service.sync(dest_guild.id)
                        results.append(f"• **Whitelist:** ✅ Panel publicado en <#{wl_ch}>")
                    except Exception as exc:
                        results.append(f"• **Whitelist:** ❌ Error al publicar ({exc})")
                else:
                    results.append("• **Whitelist:** ⚠️ No coincidió el canal de whitelist por nombre")
            else:
                results.append("• **Whitelist:** ℹ️ No estaba activo en el servidor origen")

            # 5. Creadores
            cr_service = getattr(bot, "creators", None)
            src_cr = cr_service.config.get(str(source_guild.id)) if cr_service else None
            if cr_service and src_cr and src_cr.get("enabled"):
                cr_ch = id_maps["channels"].get(src_cr.get("channel_id"))
                cr_roles = [id_maps["roles"][rid] for rid in src_cr.get("role_ids", []) if rid in id_maps["roles"]]
                if cr_ch and cr_roles:
                    try:
                        async with cr_service.lock:
                            cr_service.config[str(dest_guild.id)] = {
                                "enabled": True,
                                "channel_id": cr_ch,
                                "role_ids": cr_roles,
                                "cooldown": src_cr.get("cooldown", 300),
                            }
                            write_json(creators.CONFIG_FILE, cr_service.config)
                            await cr_service.ensure_panel(dest_guild.id)
                        results.append(f"• **Creadores:** ✅ Panel publicado en <#{cr_ch}>")
                    except Exception as exc:
                        results.append(f"• **Creadores:** ❌ Error al publicar ({exc})")
                else:
                    results.append("• **Creadores:** ⚠️ No coincidió el canal o roles de creadores")
            else:
                results.append("• **Creadores:** ℹ️ No estaba activo en el servidor origen")
        finally:
            current_guild_id.reset(token)

        embed = StudioEmbed(
            guild_id=dest_guild.id,
            title=f"{SERVER_EMOJIS['check']} Migración de Paneles Interactivos",
            description=(
                f"Origen: **{source_guild.name}** → Destino: **{dest_guild.name}**\n\n"
                + "\n".join(results)
            ),
            color=0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(
        name="todo",
        description="Migra emojis, embeds (normas, FAQ, etc.) y todos los paneles interactivos de una vez",
    )
    @app_commands.describe(
        servidor_origen_id="ID del servidor antiguo (origen)",
        evitar_duplicados="Si es True (por defecto), omite canales/paneles que ya fueron publicados aquí",
    )
    async def migrar_todo(
        interaction: discord.Interaction,
        servidor_origen_id: str,
        evitar_duplicados: bool = True,
    ):
        try:
            source_guild = _validate_source_guild(interaction, servidor_origen_id)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dest_guild = interaction.guild
        await interaction.response.defer(ephemeral=True)

        # 1. Emojis
        existing_names = {normalize_name(e.name) for e in dest_guild.emojis}
        static_count = sum(1 for e in dest_guild.emojis if not e.animated)
        animated_count = sum(1 for e in dest_guild.emojis if e.animated)
        limit = getattr(dest_guild, "emoji_limit", 50)
        emojis_copied = 0
        emojis_skipped = 0
        for emoji in source_guild.emojis:
            if normalize_name(emoji.name) in existing_names:
                emojis_skipped += 1
                continue
            if (emoji.animated and animated_count >= limit) or (not emoji.animated and static_count >= limit):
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
                emojis_copied += 1
                await asyncio.sleep(0.35)
            except discord.HTTPException:
                pass

        # Rebuild ID maps AFTER copying emojis so new emoji IDs are remapped
        id_maps = build_id_maps(source_guild, dest_guild)
        pairs = match_text_channels(source_guild, dest_guild)

        # 2. Static embeds (normas, faq, info, etc.) + detect interactive panels
        embeds_migrated = 0
        embeds_channels = []
        ticket_dest_channel = None
        verify_dest_channel = None
        detected_verify_custom_id = None

        for src_ch, dst_ch in pairs:
            static_to_send = []
            try:
                async for msg in src_ch.history(limit=50, oldest_first=True):
                    if not msg.author.bot:
                        continue
                    if msg.components:
                        cids = _extract_component_custom_ids(msg)
                        if not ticket_dest_channel and "ticket_category_select" in cids:
                            ticket_dest_channel = dst_ch
                        if not verify_dest_channel:
                            for cid in cids:
                                if cid.startswith("verify_button_"):
                                    verify_dest_channel = dst_ch
                                    detected_verify_custom_id = cid
                                    break
                        continue
                    for src_embed in msg.embeds:
                        static_to_send.append(clone_embed_for_guild(src_embed, dest_guild.id, id_maps))
            except discord.Forbidden:
                continue

            if not static_to_send:
                continue
            if evitar_duplicados and await _channel_has_bot_embeds(dst_ch):
                embeds_channels.append(f"• {dst_ch.mention}: ⏭️ Ya tiene embeds (omitido)")
                continue

            sent_here = 0
            try:
                for cloned in static_to_send:
                    await dst_ch.send(embed=cloned, allowed_mentions=discord.AllowedMentions.none())
                    sent_here += 1
                    await asyncio.sleep(0.35)
                embeds_migrated += sent_here
                embeds_channels.append(f"• {dst_ch.mention}: ✅ {sent_here} embed(s)")
            except discord.HTTPException:
                embeds_channels.append(f"• {dst_ch.mention}: ❌ Error al enviar")

        # 3. Interactive panels
        panel_results = []
        token = current_guild_id.set(dest_guild.id)
        try:
            # 3a. Tickets
            src_ticket_cfg = ticket.get_guild_ticket_settings(source_guild.id)
            new_cat = id_maps["channels"].get(src_ticket_cfg["ticket_category_id"]) if src_ticket_cfg["ticket_category_id"] else None
            new_sup = id_maps["roles"].get(src_ticket_cfg["support_role_id"]) if src_ticket_cfg["support_role_id"] else None
            new_tr = id_maps["channels"].get(src_ticket_cfg["transcript_channel_id"]) if src_ticket_cfg["transcript_channel_id"] else None
            if new_cat or new_sup or new_tr:
                ticket.set_guild_ticket_settings(
                    dest_guild.id,
                    ticket_category_id=new_cat,
                    support_role_id=new_sup,
                    transcript_channel_id=new_tr,
                )

            if ticket_dest_channel and ticket.ticket_configs:
                if evitar_duplicados and await _channel_has_component(ticket_dest_channel, "ticket_category_select"):
                    panel_results.append(f"• **Tickets:** ⏭️ Ya publicado en {ticket_dest_channel.mention}")
                else:
                    config_id = "ticket_1" if "ticket_1" in ticket.ticket_configs else next(iter(ticket.ticket_configs))
                    try:
                        await ticket_dest_channel.send(
                            embed=ticket.ticket_configs[config_id].to_embed(),
                            view=ticket.TicketSelectView(),
                        )
                        panel_results.append(f"• **Tickets:** ✅ Publicado en {ticket_dest_channel.mention}")
                    except Exception as exc:
                        panel_results.append(f"• **Tickets:** ❌ {exc}")
            else:
                panel_results.append("• **Tickets:** ⚠️ Sin canal coincidente")

            # 3b. Verificación
            ver_custom_id = detected_verify_custom_id
            if not ver_custom_id:
                for cid, cfg in verificacion.verification_roles.items():
                    rid = cfg.get("role_id") if isinstance(cfg, dict) else int(cfg)
                    if rid in id_maps["roles"]:
                        ver_custom_id = cid
                        break
            if ver_custom_id and ver_custom_id in verificacion.verification_roles:
                src_vcfg = verificacion.verification_roles[ver_custom_id]
                src_role_id = src_vcfg.get("role_id") if isinstance(src_vcfg, dict) else int(src_vcfg)
                use_captcha = src_vcfg.get("use_captcha", True) if isinstance(src_vcfg, dict) else True
                dest_role_id = id_maps["roles"].get(int(src_role_id))
                if not verify_dest_channel and isinstance(src_vcfg, dict) and src_vcfg.get("channel_id"):
                    mapped_ch_id = id_maps["channels"].get(int(src_vcfg["channel_id"]))
                    if mapped_ch_id:
                        verify_dest_channel = dest_guild.get_channel(mapped_ch_id)

                if dest_role_id and verify_dest_channel:
                    if evitar_duplicados and await _channel_has_component(verify_dest_channel, "verify_button_"):
                        panel_results.append(f"• **Verificación:** ⏭️ Ya publicado en {verify_dest_channel.mention}")
                    else:
                        src_ver_id = ver_custom_id.replace("verify_button_", "", 1)
                        dest_ver_id = f"verification_{dest_guild.id}"
                        dest_custom_id = f"verify_button_{dest_ver_id}"
                        template = (
                            verificacion.verification_embeds.get(src_ver_id)
                            or next(iter(verificacion.verification_embeds.values()), None)
                        )
                        if template:
                            verificacion.verification_embeds[dest_ver_id] = dict(template)
                            verificacion.save_verification_embeds()
                        btn_emoji = verificacion.get_verification_button_emoji(src_ver_id)
                        verificacion.verification_buttons[dest_ver_id] = {"emoji": btn_emoji}
                        verificacion.save_verification_buttons()
                        verificacion.verification_roles[dest_custom_id] = {
                            "role_id": int(dest_role_id),
                            "use_captcha": bool(use_captcha),
                            "channel_id": verify_dest_channel.id,
                        }
                        verificacion.save_verification_roles()
                        v_builder = verificacion.EmbedBuilder().from_dict(verificacion.verification_embeds.get(dest_ver_id, {}))
                        v_view = verificacion.VerificationView(int(dest_role_id), dest_custom_id, bool(use_captcha), btn_emoji)
                        bot.add_view(v_view)
                        try:
                            sent = await verify_dest_channel.send(embed=v_builder.to_embed(), view=v_view)
                            verificacion.verification_roles[dest_custom_id]["message_id"] = sent.id
                            verificacion.save_verification_roles()
                            panel_results.append(
                                f"• **Verificación:** ✅ Publicado en {verify_dest_channel.mention} (<@&{dest_role_id}>)"
                            )
                        except Exception as exc:
                            panel_results.append(f"• **Verificación:** ❌ {exc}")
                else:
                    src_role_obj = source_guild.get_role(int(src_role_id))
                    missing = []
                    if not dest_role_id:
                        missing.append(f"rol `{src_role_obj.name if src_role_obj else src_role_id}`")
                    if not verify_dest_channel:
                        missing.append("canal de verificación")
                    panel_results.append(f"• **Verificación:** ⚠️ Faltó emparejar {', '.join(missing)}")
            else:
                panel_results.append("• **Verificación:** ⚠️ Sin configuración origen")

            # 3c. Sugerencias
            sug_service = getattr(bot, "suggestions", None)
            src_sug = sug_service.config.get(str(source_guild.id)) if sug_service else None
            if sug_service and src_sug and src_sug.get("enabled"):
                pub_ch = id_maps["channels"].get(src_sug.get("public_channel_id"))
                stf_ch = id_maps["channels"].get(src_sug.get("staff_channel_id"))
                rev_role = id_maps["roles"].get(src_sug.get("review_role_id"))
                cmd_role = id_maps["roles"].get(src_sug.get("command_role_id")) if src_sug.get("command_role_id") else None
                if pub_ch and stf_ch and rev_role:
                    new_sug = {
                        "enabled": True,
                        "public_channel_id": pub_ch,
                        "staff_channel_id": stf_ch,
                        "review_role_id": rev_role,
                    }
                    if cmd_role:
                        new_sug["command_role_id"] = cmd_role
                    try:
                        async with sug_service.lock:
                            sug_service.config[str(dest_guild.id)] = new_sug
                            write_json(suggestions.CONFIG_FILE, sug_service.config)
                            await sug_service.move_panel(dest_guild.id)
                        panel_results.append(f"• **Sugerencias:** ✅ Publicado en <#{pub_ch}>")
                    except Exception as exc:
                        panel_results.append(f"• **Sugerencias:** ❌ {exc}")
                else:
                    panel_results.append("• **Sugerencias:** ⚠️ Faltó coincidencia de canal público/staff o rol revisión")
            else:
                panel_results.append("• **Sugerencias:** ℹ️ Inactivo en origen")

            # 3d. Whitelist
            wl_service = getattr(bot, "whitelist", None)
            src_wl = wl_service.config.get(str(source_guild.id)) if wl_service else None
            if wl_service and src_wl and src_wl.get("enabled"):
                wl_ch = id_maps["channels"].get(src_wl.get("channel_id"))
                if wl_ch:
                    try:
                        async with wl_service.lock:
                            wl_service.config[str(dest_guild.id)] = {
                                "enabled": True,
                                "channel_id": wl_ch,
                                "page": 0,
                            }
                            write_json(whitelist.CONFIG_FILE, wl_service.config)
                            await wl_service.sync(dest_guild.id)
                        panel_results.append(f"• **Whitelist:** ✅ Publicado en <#{wl_ch}>")
                    except Exception as exc:
                        panel_results.append(f"• **Whitelist:** ❌ {exc}")
                else:
                    panel_results.append("• **Whitelist:** ⚠️ Sin canal coincidente")
            else:
                panel_results.append("• **Whitelist:** ℹ️ Inactivo en origen")

            # 3e. Creadores
            cr_service = getattr(bot, "creators", None)
            src_cr = cr_service.config.get(str(source_guild.id)) if cr_service else None
            if cr_service and src_cr and src_cr.get("enabled"):
                cr_ch = id_maps["channels"].get(src_cr.get("channel_id"))
                cr_roles = [id_maps["roles"][rid] for rid in src_cr.get("role_ids", []) if rid in id_maps["roles"]]
                if cr_ch and cr_roles:
                    try:
                        async with cr_service.lock:
                            cr_service.config[str(dest_guild.id)] = {
                                "enabled": True,
                                "channel_id": cr_ch,
                                "role_ids": cr_roles,
                                "cooldown": src_cr.get("cooldown", 300),
                            }
                            write_json(creators.CONFIG_FILE, cr_service.config)
                            await cr_service.ensure_panel(dest_guild.id)
                        panel_results.append(f"• **Creadores:** ✅ Publicado en <#{cr_ch}>")
                    except Exception as exc:
                        panel_results.append(f"• **Creadores:** ❌ {exc}")
                else:
                    panel_results.append("• **Creadores:** ⚠️ Sin canal o roles coincidentes")
            else:
                panel_results.append("• **Creadores:** ℹ️ Inactivo en origen")
        finally:
            current_guild_id.reset(token)

        embeds_block = "\n".join(embeds_channels[:12]) if embeds_channels else "Sin embeds estáticos nuevos."
        embed = StudioEmbed(
            guild_id=dest_guild.id,
            title=f"{SERVER_EMOJIS['check']} Migración Completa",
            description=(
                f"Origen: **{source_guild.name}** → Destino: **{dest_guild.name}**\n"
                f"**Emojis:** {emojis_copied} copiados · {emojis_skipped} ya existían\n"
                f"**Canales coincidentes:** {len(pairs)} · **Roles mapeados:** {len(id_maps['roles'])}"
            ),
            color=0x2ECC71,
        )
        embed.add_field(name="Paneles Interactivos", value="\n".join(panel_results), inline=False)
        embed.add_field(name=f"Embeds Estáticos ({embeds_migrated} enviados)", value=embeds_block, inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @bot.tree.command(
        name="actualizar_banner",
        description="Sube una imagen y actualiza automáticamente el banner de un embed publicado sin borrar botones",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    @app_commands.describe(
        canal="Canal donde está publicado el embed del bot",
        imagen="Nueva imagen/banner para subir (PNG, JPG, GIF o WEBP, máx. 8 MB)",
        mensaje_id="Opcional: ID del mensaje del embed (si se omite, actualiza el último embed del bot en ese canal)",
        panel="Opcional: guardar también este banner como predeterminado para ese panel en este servidor",
    )
    @app_commands.choices(
        panel=[
            app_commands.Choice(name="Tickets", value="tickets"),
            app_commands.Choice(name="Verificación", value="verificacion"),
            app_commands.Choice(name="Sugerencias", value="sugerencias"),
            app_commands.Choice(name="Whitelist", value="whitelist"),
            app_commands.Choice(name="Creadores", value="creadores"),
            app_commands.Choice(name="Minecraft IP", value="ip"),
            app_commands.Choice(name="Reglas", value="reglas"),
            app_commands.Choice(name="FAQ", value="faq"),
        ]
    )
    async def actualizar_banner(
        interaction: discord.Interaction,
        canal: discord.TextChannel,
        imagen: discord.Attachment,
        mensaje_id: Optional[str] = None,
        panel: Optional[app_commands.Choice[str]] = None,
    ):
        if not (
            interaction.guild is not None
            and isinstance(interaction.user, discord.Member)
            and interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "❌ Solo administradores pueden actualizar banners.",
                ephemeral=True,
            )
            return

        if canal.guild.id != interaction.guild_id:
            await interaction.response.send_message("❌ Selecciona un canal de este servidor.", ephemeral=True)
            return

        if imagen.size > bot_profile.MAX_IMAGE_BYTES:
            await interaction.response.send_message("❌ La imagen supera el límite máximo de 8 MB.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            image_bytes = await imagen.read()
            mime = bot_profile.detect_image_mime(image_bytes)
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return

        target_message = None
        if mensaje_id:
            cleaned_id = mensaje_id.strip()
            if not cleaned_id.isdigit():
                await interaction.followup.send("❌ `mensaje_id` debe ser un ID numérico válido.", ephemeral=True)
                return
            try:
                target_message = await canal.fetch_message(int(cleaned_id))
            except discord.NotFound:
                await interaction.followup.send("❌ No encontré ningún mensaje con ese ID en ese canal.", ephemeral=True)
                return
            except discord.Forbidden:
                await interaction.followup.send("❌ No tengo permisos para leer mensajes en ese canal.", ephemeral=True)
                return
        else:
            try:
                async for msg in canal.history(limit=50):
                    if msg.author.id == bot.user.id and msg.embeds:
                        target_message = msg
                        break
            except discord.Forbidden:
                await interaction.followup.send("❌ No tengo permisos para leer el historial de ese canal.", ephemeral=True)
                return

        if target_message is None:
            await interaction.followup.send(
                "❌ No encontré ningún mensaje del bot con embeds en ese canal.",
                ephemeral=True,
            )
            return

        if target_message.author.id != bot.user.id:
            await interaction.followup.send(
                "❌ Solo puedo editar embeds enviados por este bot.",
                ephemeral=True,
            )
            return

        if not target_message.embeds:
            await interaction.followup.send("❌ Ese mensaje no contiene ningún embed.", ephemeral=True)
            return

        ext = MIME_TO_EXT[mime]
        filename = f"banner.{ext}"
        updated_embeds = build_updated_banner_embeds(target_message.embeds, filename, interaction.guild_id)
        file = discord.File(io.BytesIO(image_bytes), filename=filename)

        try:
            edited = await target_message.edit(embeds=updated_embeds, attachments=[file])
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ No pude actualizar el embed: {exc}", ephemeral=True)
            return

        saved_panel_note = ""
        if panel is not None:
            banner_url = None
            if edited.embeds and edited.embeds[-1].image and edited.embeds[-1].image.url:
                banner_url = edited.embeds[-1].image.url
            elif edited.attachments:
                banner_url = edited.attachments[0].url
            if banner_url:
                set_guild_banner(interaction.guild_id, panel.value, banner_url)
                saved_panel_note = f"\n• **Guardado para panel:** `{panel.name}` en este servidor"

        embed = StudioEmbed(
            guild_id=interaction.guild_id,
            title=f"{SERVER_EMOJIS['check']} Banner Actualizado",
            description=(
                f"Se actualizó la imagen del embed en {canal.mention} sin borrar el mensaje ni sus botones.\n"
                f"• **Mensaje:** [Ir al embed]({edited.jump_url}){saved_panel_note}"
            ),
            color=0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    bot.tree.add_command(group)
