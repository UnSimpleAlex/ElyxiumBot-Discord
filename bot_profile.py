"""Per-guild bot profile and embed branding customization (nickname, avatar, banner, bio, footer)."""
import base64
import time
from typing import Optional

import discord
from discord import app_commands

from common import SERVER_EMOJIS, StudioEmbed, get_guild_branding, read_json, write_json


PROFILES_FILE = "data/bot_profiles.json"
MAX_NICK_LENGTH = 32
MAX_BIO_LENGTH = 190
MAX_FOOTER_LENGTH = 128
MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB

ALLOWED_RESET_FIELDS = ("todo", "nombre", "descripcion", "logo", "banner", "footer")


def detect_image_mime(data: bytes) -> str:
    """Detect supported image MIME types from raw magic bytes."""
    if not data:
        raise ValueError("El archivo de imagen está vacío.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("La imagen supera el límite máximo de 8 MB.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Formato de imagen no soportado. Usa PNG, JPG, GIF o WEBP.")


def encode_image_data_uri(data: bytes) -> str:
    """Encode raw image bytes as a base64 Data URI accepted by Discord API."""
    mime = detect_image_mime(data)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def validate_nick(nick: str) -> str:
    cleaned = nick.strip()
    if not cleaned:
        raise ValueError("El nombre del bot no puede estar vacío.")
    if len(cleaned) > MAX_NICK_LENGTH:
        raise ValueError(f"El nombre del bot no puede superar los {MAX_NICK_LENGTH} caracteres.")
    return cleaned


def validate_bio(bio: str) -> str:
    cleaned = bio.strip()
    if not cleaned:
        raise ValueError("La descripción del bot no puede estar vacía.")
    if len(cleaned) > MAX_BIO_LENGTH:
        raise ValueError(f"La descripción del bot no puede superar los {MAX_BIO_LENGTH} caracteres.")
    return cleaned


def validate_footer(footer: str) -> str:
    cleaned = footer.strip()
    if not cleaned:
        raise ValueError("El texto del footer no puede estar vacío.")
    if len(cleaned) > MAX_FOOTER_LENGTH:
        raise ValueError(f"El texto del footer no puede superar los {MAX_FOOTER_LENGTH} caracteres.")
    return cleaned


def build_guild_avatar_url(guild_id: int, user_id: Optional[int], avatar_hash: Optional[str]) -> Optional[str]:
    """Build a permanent Discord CDN URL for a guild-specific avatar hash."""
    if not user_id or not avatar_hash:
        return None
    ext = "gif" if str(avatar_hash).startswith("a_") else "png"
    return f"https://cdn.discordapp.com/guilds/{guild_id}/users/{user_id}/avatars/{avatar_hash}.{ext}"


class BotProfileService:
    def __init__(self, bot):
        self.bot = bot
        self.profiles = read_json(PROFILES_FILE, {})

    def get_guild_profile(self, guild_id: int) -> dict:
        return dict(self.profiles.get(str(guild_id), {}))

    def _save_guild_profile(self, guild_id: int, updates: dict, actor_id: Optional[int] = None) -> dict:
        key = str(guild_id)
        current = dict(self.profiles.get(key, {}))
        current.update(updates)
        current["updated_at"] = time.time()
        if actor_id is not None:
            current["updated_by"] = actor_id
        self.profiles[key] = current
        write_json(PROFILES_FILE, self.profiles)
        return current

    async def patch_guild_member_me(self, guild_id: int, payload: dict) -> dict:
        route = discord.http.Route(
            "PATCH",
            "/guilds/{guild_id}/members/@me",
            guild_id=guild_id,
        )
        return await self.bot.http.request(route, json=payload)

    def _extract_logo_url(self, guild_id: int, response: Optional[dict]) -> Optional[str]:
        if not isinstance(response, dict):
            return None
        avatar_hash = response.get("avatar")
        user_obj = response.get("user") if isinstance(response.get("user"), dict) else {}
        user_id = user_obj.get("id") or getattr(getattr(self.bot, "user", None), "id", None)
        return build_guild_avatar_url(guild_id, user_id, avatar_hash)

    async def update_profile(
        self,
        guild_id: int,
        *,
        nick: Optional[str] = None,
        bio: Optional[str] = None,
        avatar_bytes: Optional[bytes] = None,
        banner_bytes: Optional[bytes] = None,
        footer_text: Optional[str] = None,
        actor_id: Optional[int] = None,
    ) -> dict:
        payload = {}
        saved_updates = {}

        if nick is not None:
            validated_nick = validate_nick(nick)
            payload["nick"] = validated_nick
            saved_updates["nick"] = validated_nick

        if bio is not None:
            validated_bio = validate_bio(bio)
            payload["bio"] = validated_bio
            saved_updates["bio"] = validated_bio

        if avatar_bytes is not None:
            payload["avatar"] = encode_image_data_uri(avatar_bytes)
            saved_updates["has_custom_avatar"] = True

        if banner_bytes is not None:
            payload["banner"] = encode_image_data_uri(banner_bytes)
            saved_updates["has_custom_banner"] = True

        if footer_text is not None:
            saved_updates["footer_text"] = validate_footer(footer_text)

        if not payload and not saved_updates:
            raise ValueError(
                "Debes indicar al menos un campo para actualizar (nombre, descripción, logo, banner o footer)."
            )

        if payload:
            response = await self.patch_guild_member_me(guild_id, payload)
            if avatar_bytes is not None:
                cdn_url = self._extract_logo_url(guild_id, response)
                if cdn_url:
                    saved_updates["logo_url"] = cdn_url

        return self._save_guild_profile(guild_id, saved_updates, actor_id=actor_id)

    async def reset_profile(
        self,
        guild_id: int,
        campo: str = "todo",
        *,
        actor_id: Optional[int] = None,
    ) -> dict:
        if campo not in ALLOWED_RESET_FIELDS:
            raise ValueError("Campo inválido para restablecer.")

        payload = {}
        saved_updates = {}

        if campo in ("todo", "nombre"):
            payload["nick"] = None
            saved_updates["nick"] = None
        if campo in ("todo", "descripcion"):
            payload["bio"] = None
            saved_updates["bio"] = None
        if campo in ("todo", "logo"):
            payload["avatar"] = None
            saved_updates["has_custom_avatar"] = False
            saved_updates["logo_url"] = None
        if campo in ("todo", "banner"):
            payload["banner"] = None
            saved_updates["has_custom_banner"] = False
        if campo in ("todo", "footer"):
            saved_updates["footer_text"] = None

        if payload:
            await self.patch_guild_member_me(guild_id, payload)
        return self._save_guild_profile(guild_id, saved_updates, actor_id=actor_id)


def _is_guild_admin(interaction: discord.Interaction) -> bool:
    return (
        interaction.guild is not None
        and isinstance(interaction.user, discord.Member)
        and interaction.user.guild_permissions.administrator
    )


def _format_http_error(exc: discord.HTTPException) -> str:
    if isinstance(exc, discord.Forbidden):
        return (
            "No tengo permisos suficientes para actualizar mi perfil en este servidor. "
            "Verifica que el bot tenga el permiso **Cambiar apodo** (`Change Nickname`)."
        )
    return f"Discord rechazó la actualización del perfil: {exc.text or exc}"


def setup(bot):
    service = BotProfileService(bot)
    bot.bot_profile_service = service

    group = app_commands.Group(
        name="perfil_bot",
        description="Personaliza el nombre, logo, banner, descripción y footer del bot en este servidor",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    @group.command(
        name="configurar",
        description="Cambia el nombre, logo, banner, descripción o footer del bot en este servidor",
    )
    @app_commands.describe(
        nombre="Nuevo nombre del bot y marca en embeds en este servidor (máx. 32 caracteres)",
        descripcion="Nueva descripción (bio) del bot en este servidor (máx. 190 caracteres)",
        logo="Nueva imagen de avatar/logo del bot y footer en este servidor (PNG, JPG, GIF o WEBP)",
        banner="Nueva imagen de banner del bot en este servidor (PNG, JPG, GIF o WEBP)",
        footer="Texto personalizado del footer de los embeds (si se omite, usa el nombre configurado)",
    )
    async def configurar_perfil(
        interaction: discord.Interaction,
        nombre: Optional[str] = None,
        descripcion: Optional[str] = None,
        logo: Optional[discord.Attachment] = None,
        banner: Optional[discord.Attachment] = None,
        footer: Optional[str] = None,
    ):
        if not _is_guild_admin(interaction):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden personalizar el perfil del bot.",
                ephemeral=True,
            )
            return

        if nombre is None and descripcion is None and logo is None and banner is None and footer is None:
            await interaction.response.send_message(
                "Debes indicar al menos un campo para cambiar: `nombre`, `descripcion`, `logo`, `banner` o `footer`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            avatar_bytes = None
            if logo is not None:
                if logo.size > MAX_IMAGE_BYTES:
                    raise ValueError("El logo supera el límite máximo de 8 MB.")
                avatar_bytes = await logo.read()

            banner_bytes = None
            if banner is not None:
                if banner.size > MAX_IMAGE_BYTES:
                    raise ValueError("El banner supera el límite máximo de 8 MB.")
                banner_bytes = await banner.read()

            saved = await service.update_profile(
                interaction.guild_id,
                nick=nombre,
                bio=descripcion,
                avatar_bytes=avatar_bytes,
                banner_bytes=banner_bytes,
                footer_text=footer,
                actor_id=interaction.user.id,
            )
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ {_format_http_error(exc)}", ephemeral=True)
            return

        branding = get_guild_branding(interaction.guild_id)
        cambios = []
        if nombre is not None:
            cambios.append(f"• **Nombre y marca en embeds:** `{saved.get('nick')}`")
        if descripcion is not None:
            cambios.append(f"• **Descripción:** {saved.get('bio')}")
        if logo is not None:
            cambios.append("• **Logo (perfil y footer):** Actualizado para este servidor")
        if banner is not None:
            cambios.append("• **Banner:** Actualizado para este servidor")
        if footer is not None or nombre is not None:
            cambios.append(f"• **Footer de embeds:** `{branding['footer_text']}`")

        embed = StudioEmbed(
            guild_id=interaction.guild_id,
            title=f"{SERVER_EMOJIS['check']} Perfil del Bot Actualizado",
            description="Se aplicaron los cambios únicamente en este servidor:\n\n" + "\n".join(cambios),
            color=0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(name="ver", description="Muestra la configuración actual del perfil del bot en este servidor")
    async def ver_perfil(interaction: discord.Interaction):
        if not _is_guild_admin(interaction):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden ver esta configuración.",
                ephemeral=True,
            )
            return

        saved = service.get_guild_profile(interaction.guild_id)
        branding = get_guild_branding(interaction.guild_id)
        me = interaction.guild.me if interaction.guild else None
        current_nick = saved.get("nick") or (me.nick if me and me.nick else "Por defecto (nombre global)")
        current_bio = saved.get("bio") or "Por defecto (sin descripción personalizada)"
        logo_status = "Personalizado en este servidor" if saved.get("has_custom_avatar") else "Por defecto (global)"
        banner_status = "Personalizado en este servidor" if saved.get("has_custom_banner") else "Por defecto (global)"

        embed = StudioEmbed(
            guild_id=interaction.guild_id,
            title=f"{SERVER_EMOJIS['badge']} Perfil del Bot en este Servidor",
            description=f"Configuración activa para **{interaction.guild.name}**:",
            color=0x3498DB,
        )
        embed.add_field(name="Nombre", value=f"`{current_nick}`", inline=True)
        embed.add_field(name="Logo", value=logo_status, inline=True)
        embed.add_field(name="Banner", value=banner_status, inline=True)
        embed.add_field(name="Footer de embeds", value=f"`{branding['footer_text']}`", inline=False)
        embed.add_field(name="Descripción", value=current_bio, inline=False)

        if me and me.display_avatar:
            embed.set_thumbnail(url=me.display_avatar.url)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @group.command(name="restablecer", description="Restablece el perfil del bot en este servidor a los valores globales")
    @app_commands.describe(campo="Qué parte del perfil quieres restablecer")
    @app_commands.choices(
        campo=[
            app_commands.Choice(name="Todo (nombre, descripción, logo, banner y footer)", value="todo"),
            app_commands.Choice(name="Solo nombre", value="nombre"),
            app_commands.Choice(name="Solo descripción", value="descripcion"),
            app_commands.Choice(name="Solo logo", value="logo"),
            app_commands.Choice(name="Solo banner", value="banner"),
            app_commands.Choice(name="Solo footer de embeds", value="footer"),
        ]
    )
    async def restablecer_perfil(
        interaction: discord.Interaction,
        campo: app_commands.Choice[str] = None,
    ):
        if not _is_guild_admin(interaction):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden restablecer el perfil del bot.",
                ephemeral=True,
            )
            return

        selected = campo.value if campo is not None else "todo"
        await interaction.response.defer(ephemeral=True)

        try:
            await service.reset_profile(
                interaction.guild_id,
                selected,
                actor_id=interaction.user.id,
            )
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ {_format_http_error(exc)}", ephemeral=True)
            return

        labels = {
            "todo": "todo el perfil (nombre, descripción, logo, banner y footer)",
            "nombre": "el nombre",
            "descripcion": "la descripción",
            "logo": "el logo",
            "banner": "el banner",
            "footer": "el footer de los embeds",
        }
        embed = StudioEmbed(
            guild_id=interaction.guild_id,
            title=f"{SERVER_EMOJIS['check']} Perfil del Bot Restablecido",
            description=f"Se restableció **{labels[selected]}** del bot en este servidor a su valor global.",
            color=0x2ECC71,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    bot.tree.add_command(group)
    return service
