import contextvars
import json
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path

import discord
from discord import app_commands


DATA_DIR = Path("data")
GUILD_PROFILES_FILE = DATA_DIR / "bot_profiles.json"
BRAND_NAME = 'Elyxium Studio'
BRAND_FOOTER = '© Elyxium Studio Copyright 2026'
BRAND_LOGO = 'https://res.cloudinary.com/y08rn1qr/image/upload/v1790138294/IsotipoSinFondo.png'
MONOSPACE_BRAND_NAME = '𝙴𝙻𝚈𝚇𝙸𝚄𝙼 𝚂𝚃𝚄𝙳𝙸𝙾'
BRAND_NAME_PATTERN = re.compile(r'elyxium\s+studio', re.IGNORECASE)

current_guild_id: contextvars.ContextVar = contextvars.ContextVar('current_guild_id', default=None)
_guild_profiles_cache = None
TICKET_BANNER = 'https://res.cloudinary.com/y08rn1qr/image/upload/v1791069402/11f5e871-f272-4896-bea5-9564d8b268d5.png'
FAQ_BANNER = 'https://res.cloudinary.com/y08rn1qr/image/upload/v1791075301/d26f357d-d37d-4c81-b3f2-9fe7cf55ff0a.png'
VERIFICATION_BANNER = 'https://res.cloudinary.com/y08rn1qr/image/upload/v1791069538/5011a91b-0071-461f-aed7-7628c445bd4c.png'
SERVER_EMOJIS = {
    'document': '<:1418788298029273125:1552144675413172284>',
    'key': '<:1423423792872689755:1552181100187750430>',
    'shield': '<:892934806625726514:1555815286085652531>',
    'pencil': '<:1366121378494812271:1555793470545862756>',
    'check': '<:1423392237466681355:1552194563832291368>',
    'ban': '<:1002617024486322356:1555793553114931280>',
    'warning': '<:1418788295361429564:1552144656786002041>',
    'wrench': '<:12009211066101309941:1552328661338689636>',
    'heart': '<:1366143527997935696:1555793537600192512>',
    'announcement': '<:1418786420486836314:1552144609126125578>',
    'badge': '<:975769597309517904:1555793557246189639>',
    'community': '<:975766369503170630:1555793559565893712>',
    'game': '<:1176227736625356971:1555793549713215560>',
    'security': '<:1418788292278751264:1552144638138388570>',
    'online': '<:1418709661737156829:1552151559985692752>',
    'youtube': '<:1423392300423450707:1556072532405256372>',
    'kick': '<:1270252530789515284:1556072535114649650>',
    'tiktok': '<:1423561195256025098:1556072537153347614>',
    'twitch': '<:1423392306429558824:1556072539539898469>',
}
CUSTOM_EMOJI_PATTERN = re.compile(r'<a?:[A-Za-z0-9_]+:(\d+)>')
TICKET_OPTION_EMOJIS = {
    'soporte': SERVER_EMOJIS['wrench'],
    'consulta': SERVER_EMOJIS['document'],
    'reportar': SERVER_EMOJIS['warning'],
    'sugerencia': SERVER_EMOJIS['pencil'],
    'otro': SERVER_EMOJIS['community'],
}
DEFAULT_EMOJI_PATTERN = re.compile(r'[\U0001f000-\U0001faff\u2600-\u27bf][\ufe0e\ufe0f]?(?:\u200d[\U0001f000-\U0001faff\u2600-\u27bf][\ufe0e\ufe0f]?)*')


def server_emoji_text(text, limit=4096):
    text = str(text)
    budget = limit - len(DEFAULT_EMOJI_PATTERN.sub('', text))
    def replace(match):
        nonlocal budget
        symbol = match.group()[0]
        key = {'🔑': 'key', '🔒': 'shield', '🛡': 'shield', '💡': 'pencil',
               '📝': 'pencil', '✏': 'pencil', '✅': 'check', '✔': 'check',
               '❌': 'ban', '🚫': 'ban', '⚠': 'warning', '🛠': 'wrench',
               '🔧': 'wrench'}.get(symbol, 'document')
        replacement = SERVER_EMOJIS[key]
        if len(replacement) > budget:
            return ''
        budget -= len(replacement)
        return replacement
    return DEFAULT_EMOJI_PATTERN.sub(replace, text)


def unique_embed_emojis(data):
    parts = []
    for name, limit in (('title', 256), ('description', 4096)):
        if name in data:
            parts.append((data, name, limit))
    for field in data.get('fields', []):
        parts.extend(((field, 'name', 256), (field, 'value', 1024)))
    reserved = {match.group(1) for part, name, _ in parts
                for match in CUSTOM_EMOJI_PATTERN.finditer(part[name])}
    used = set()
    for part, name, limit in parts:
        budget = limit - len(part[name])
        def replace(match):
            nonlocal budget
            emoji_id = match.group(1)
            if emoji_id not in used:
                used.add(emoji_id)
                return match.group()
            for candidate in SERVER_EMOJIS.values():
                candidate_id = CUSTOM_EMOJI_PATTERN.fullmatch(candidate).group(1)
                growth = len(candidate) - len(match.group())
                if candidate_id not in reserved and candidate_id not in used and growth <= budget:
                    used.add(candidate_id)
                    budget -= growth
                    return candidate
            # Keep the text when no unused server emoji fits.
            budget += len(match.group())
            return ''
        part[name] = CUSTOM_EMOJI_PATTERN.sub(replace, part[name])


def to_monospace_text(text: str) -> str:
    """Convert ASCII alphanumerics to mathematical monospace characters for headings."""
    result = []
    for char in str(text):
        code = ord(char)
        if 65 <= code <= 90:  # A-Z
            result.append(chr(0x1D670 + (code - 65)))
        elif 97 <= code <= 122:  # a-z
            result.append(chr(0x1D68A + (code - 97)))
        elif 48 <= code <= 57:  # 0-9
            result.append(chr(0x1D7F6 + (code - 48)))
        else:
            result.append(char)
    return ''.join(result)


def invalidate_guild_profiles_cache():
    global _guild_profiles_cache
    _guild_profiles_cache = None


def _load_guild_profiles() -> dict:
    global _guild_profiles_cache
    if _guild_profiles_cache is None:
        data = read_json(GUILD_PROFILES_FILE, {})
        _guild_profiles_cache = data if isinstance(data, dict) else {}
    return _guild_profiles_cache


def get_guild_branding(guild_id=None) -> dict:
    """Return effective brand name, footer text, and logo URL for a guild."""
    resolved_id = guild_id if guild_id is not None else current_guild_id.get()
    if resolved_id is None:
        return {
            'name': BRAND_NAME,
            'footer_text': BRAND_FOOTER,
            'logo_url': BRAND_LOGO,
            'is_custom': False,
        }

    profile = _load_guild_profiles().get(str(resolved_id))
    if not isinstance(profile, dict):
        return {
            'name': BRAND_NAME,
            'footer_text': BRAND_FOOTER,
            'logo_url': BRAND_LOGO,
            'is_custom': False,
        }

    custom_name = (profile.get('nick') or '').strip() or None
    custom_footer = (profile.get('footer_text') or '').strip() or None
    custom_logo = (profile.get('logo_url') or '').strip() or None

    name = custom_name or BRAND_NAME
    if custom_footer:
        footer_text = custom_footer
    elif custom_name:
        footer_text = f'© {custom_name} Copyright 2026'
    else:
        footer_text = BRAND_FOOTER

    logo_url = custom_logo or BRAND_LOGO
    is_custom = bool(custom_name or custom_footer or custom_logo)
    return {
        'name': name,
        'footer_text': footer_text,
        'logo_url': logo_url,
        'is_custom': is_custom,
    }


def get_guild_banner(guild_id, panel_key: str, default_url: str) -> str:
    """Return a guild-specific banner URL for a panel if configured, else default_url."""
    resolved_id = guild_id if guild_id is not None else current_guild_id.get()
    if resolved_id is None:
        return default_url
    profile = _load_guild_profiles().get(str(resolved_id))
    if not isinstance(profile, dict):
        return default_url
    banners = profile.get('banners')
    if isinstance(banners, dict) and banners.get(panel_key):
        return banners[panel_key]
    return default_url


def set_guild_banner(guild_id: int, panel_key: str, url: str) -> dict:
    """Persist a guild-specific banner URL for a panel key in bot_profiles.json."""
    profiles = dict(_load_guild_profiles())
    key = str(guild_id)
    entry = dict(profiles.get(key, {}))
    banners = dict(entry.get('banners', {})) if isinstance(entry.get('banners'), dict) else {}
    banners[panel_key] = url
    entry['banners'] = banners
    profiles[key] = entry
    write_json(GUILD_PROFILES_FILE, profiles)
    return entry


def apply_brand_name(text: str, brand_name: str) -> str:
    """Replace default Elyxium Studio mentions with the guild's configured brand name."""
    if not text or not brand_name or brand_name == BRAND_NAME:
        return text
    text = text.replace(MONOSPACE_BRAND_NAME, to_monospace_text(brand_name.upper()))

    def replace_match(match):
        matched = match.group(0)
        if matched.isupper():
            return brand_name.upper()
        if matched.islower():
            return brand_name.lower()
        return brand_name

    return BRAND_NAME_PATTERN.sub(replace_match, text)


class StudioEmbed(discord.Embed):
    """Use the guild's brand signature (or default studio signature) on every embed."""
    def __init__(self, *, guild_id=None, **kwargs):
        self._guild_id = guild_id if guild_id is not None else current_guild_id.get()
        super().__init__(**kwargs)
        self.set_footer()

    def _branding(self):
        return get_guild_branding(self._guild_id)

    def to_dict(self):
        data = super().to_dict()
        branding = self._branding()
        brand_name = branding['name']

        for name in ('description',):
            if name in data:
                data[name] = server_emoji_text(apply_brand_name(data[name], brand_name))
        if 'fields' in data:
            data['fields'] = [dict(field) for field in data['fields']]
        for field in data.get('fields', []):
            for name in ('name', 'value'):
                field[name] = server_emoji_text(
                    apply_brand_name(field[name], brand_name),
                    256 if name == 'name' else 1024,
                )
        original_title = server_emoji_text(apply_brand_name(data.get('title') or '', brand_name))
        existing = CUSTOM_EMOJI_PATTERN.search(original_title)
        default_title = MONOSPACE_BRAND_NAME if brand_name == BRAND_NAME else to_monospace_text(brand_name.upper())
        title = CUSTOM_EMOJI_PATTERN.sub('', original_title).strip() or default_title
        if existing:
            emoji = existing.group()
            known = {value.split(':')[1]: value for value in SERVER_EMOJIS.values()}
            emoji = known.get(emoji.split(':')[1], emoji)
        else:
            normalized = ''.join(character for character in unicodedata.normalize('NFKD', title)
                                 if not unicodedata.combining(character)).upper()
            key = 'document'
            for keyword, candidate in (('CODIGO', 'key'), ('VERIFIC', 'shield'),
                                       ('SUGEREN', 'pencil'), ('TICKET', 'announcement'),
                                       ('ERROR', 'warning')):
                if keyword in normalized:
                    key = candidate
                    break
            emoji = SERVER_EMOJIS[key]
        data['title'] = f'{emoji} {title[:256 - len(emoji) - 1]}'
        unique_embed_emojis(data)
        return data

    def set_footer(self, *, text=None, icon_url=None):
        branding = self._branding()
        return super().set_footer(text=branding['footer_text'], icon_url=branding['logo_url'])


class ResponsiveView(discord.ui.View):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is not None:
            current_guild_id.set(interaction.guild_id)
        return True

    async def on_error(self, interaction, error, item):
        logging.error('Button failed: %s', getattr(item, 'custom_id', None),
                      exc_info=(type(error), error, error.__traceback__))
        try:
            message = 'No se pudo completar la accion. Contacta al staff y revisa los permisos del bot.'
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logging.warning('Interaction expired before error could be delivered')


class GuildModal(discord.ui.Modal):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is not None:
            current_guild_id.set(interaction.guild_id)
        return True


def configure_console():
    """Force UTF-8 console output when the host supports it."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")


def ensure_data_dir():
    DATA_DIR.mkdir(exist_ok=True)


def read_json(path, default):
    file_path = Path(path)
    if not file_path.exists():
        return default

    with file_path.open("r", encoding="utf-8") as file:
        return json.load(file)


def write_json(path, data):
    """Write JSON atomically to avoid corrupting saved bot state."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = file_path.with_suffix(file_path.suffix + ".tmp")

    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)

    os.replace(temp_path, file_path)
    if file_path.name == GUILD_PROFILES_FILE.name:
        invalidate_guild_profiles_cache()
    from storage import storage
    storage.enqueue(file_path, data)


def update_panel_banners():
    """Migrate existing panels once, after MySQL has restored their JSON copies."""
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'panel-banners-2026-10-03-v1'
    if migrations.get(version):
        return
    for filename, banner in (('ticket_configs.json', TICKET_BANNER),
                             ('verification_embeds.json', VERIFICATION_BANNER)):
        path = DATA_DIR / filename
        documents = read_json(path, {})
        for document in documents.values():
            document['image_url'] = banner
        if documents:
            write_json(path, documents)
    migrations[version] = True
    write_json(marker_path, migrations)


def update_verification_emojis():
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'verification-emojis-2026-10-03-v1'
    if migrations.get(version):
        return
    path = DATA_DIR / 'verification_embeds.json'
    documents = read_json(path, {})
    for document in documents.values():
        description = document.get('description')
        if not isinstance(description, str):
            continue
        for phrase, emoji in (('Este procedimiento garantiza', SERVER_EMOJIS['document']),
                              ('Por favor,', SERVER_EMOJIS['online'])):
            pattern = r'(?:<a?:[A-Za-z0-9_]+:\d+>\s*)?' + re.escape(phrase)
            description = re.sub(pattern, lambda match: emoji + ' ' + phrase, description)
        description = description.replace('**ORDENADA **', '**ORDENADA** ').replace('**PERSONALIZADA **', '**PERSONALIZADA** ')
        description = description.replace('**HAZ CLIC EN EL BOTÓN INFERIOR** para continuar',
                                          '**HAZ CLIC EN EL BOTÓN INFERIOR** e **INGRESA EL CÓDIGO** para continuar')
        document['description'] = description
    if documents:
        write_json(path, documents)
    migrations[version] = True
    write_json(marker_path, migrations)


def update_verification_color():
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'verification-green-2026-10-03-v1'
    if migrations.get(version):
        return
    path = DATA_DIR / 'verification_embeds.json'
    documents = read_json(path, {})
    for document in documents.values():
        document['color'] = '#2ECC71'
    if documents:
        write_json(path, documents)
    migrations[version] = True
    write_json(marker_path, migrations)


def update_ticket_option_emojis():
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'ticket-option-emojis-2026-10-03-v1'
    if migrations.get(version):
        return
    path = DATA_DIR / 'ticket_options.json'
    options = read_json(path, {})
    for key, emoji in TICKET_OPTION_EMOJIS.items():
        if isinstance(options.get(key), dict):
            options[key]['emoji'] = emoji
    if options:
        write_json(path, options)
    migrations[version] = True
    write_json(marker_path, migrations)


def update_faq_banner():
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'faq-banner-2026-10-03-v1'
    if migrations.get(version):
        return
    path = DATA_DIR / 'embeds_storage.json'
    documents = read_json(path, {})
    if isinstance(documents.get('faq'), dict):
        documents['faq']['image_url'] = FAQ_BANNER
        write_json(path, documents)
    migrations[version] = True
    write_json(marker_path, migrations)


def update_faq_profile():
    marker_path = DATA_DIR / 'appearance_migrations.json'
    migrations = read_json(marker_path, {})
    version = 'faq-without-profile-2026-10-03-v1'
    if migrations.get(version):
        return
    path = DATA_DIR / 'embeds_storage.json'
    documents = read_json(path, {})
    if isinstance(documents.get('faq'), dict):
        for name in ('thumbnail_url', 'author_name', 'author_icon'):
            documents['faq'][name] = None
        write_json(path, documents)
    migrations[version] = True
    write_json(marker_path, migrations)


def parse_hex_color(color, fallback=discord.Color.blue()):
    if not color:
        return fallback

    try:
        return int(str(color).replace("#", ""), 16)
    except (TypeError, ValueError):
        return fallback


def admin_app_check(admin_role_id):
    def predicate(interaction: discord.Interaction):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return False
        if interaction.user.guild_permissions.administrator:
            return True
        return any(role.id == admin_role_id for role in getattr(interaction.user, "roles", []))

    return app_commands.check(predicate)
