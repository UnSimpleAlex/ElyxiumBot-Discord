import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

import bot_profile
import captcha
import common
import general_embeds
import minecraft_info
import suggestions
import whitelist


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF_BYTES = b"GIF89a" + b"\x00" * 16
WEBP_BYTES = b"RIFF\x10\x00\x00\x00WEBP" + b"\x00" * 8


class BotProfileValidationTests(unittest.TestCase):
    def test_detect_image_mime_supported_formats(self):
        self.assertEqual(bot_profile.detect_image_mime(PNG_BYTES), "image/png")
        self.assertEqual(bot_profile.detect_image_mime(JPEG_BYTES), "image/jpeg")
        self.assertEqual(bot_profile.detect_image_mime(GIF_BYTES), "image/gif")
        self.assertEqual(bot_profile.detect_image_mime(WEBP_BYTES), "image/webp")

    def test_detect_image_mime_rejects_invalid_and_oversized(self):
        with self.assertRaises(ValueError):
            bot_profile.detect_image_mime(b"")
        with self.assertRaises(ValueError):
            bot_profile.detect_image_mime(b"not an image")
        with self.assertRaises(ValueError):
            bot_profile.detect_image_mime(PNG_BYTES + b"\x00" * bot_profile.MAX_IMAGE_BYTES)

    def test_encode_image_data_uri(self):
        uri = bot_profile.encode_image_data_uri(PNG_BYTES)
        expected_b64 = base64.b64encode(PNG_BYTES).decode("ascii")
        self.assertEqual(uri, f"data:image/png;base64,{expected_b64}")

    def test_validate_nick_bio_and_footer_limits(self):
        self.assertEqual(bot_profile.validate_nick("  MiBot  "), "MiBot")
        self.assertEqual(bot_profile.validate_bio("  Bio del bot  "), "Bio del bot")
        self.assertEqual(bot_profile.validate_footer("  © MiBot 2026  "), "© MiBot 2026")
        with self.assertRaises(ValueError):
            bot_profile.validate_nick("   ")
        with self.assertRaises(ValueError):
            bot_profile.validate_nick("A" * 33)
        with self.assertRaises(ValueError):
            bot_profile.validate_bio("   ")
        with self.assertRaises(ValueError):
            bot_profile.validate_bio("B" * 191)
        with self.assertRaises(ValueError):
            bot_profile.validate_footer("   ")
        with self.assertRaises(ValueError):
            bot_profile.validate_footer("C" * 129)

    def test_build_guild_avatar_url(self):
        self.assertEqual(
            bot_profile.build_guild_avatar_url(111, 555, "abc123"),
            "https://cdn.discordapp.com/guilds/111/users/555/avatars/abc123.png",
        )
        self.assertEqual(
            bot_profile.build_guild_avatar_url(111, 555, "a_anim99"),
            "https://cdn.discordapp.com/guilds/111/users/555/avatars/a_anim99.gif",
        )
        self.assertIsNone(bot_profile.build_guild_avatar_url(111, 555, None))


class BotProfileServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = SimpleNamespace(
            request=AsyncMock(return_value={"avatar": "hash_avatar_1", "user": {"id": 777}})
        )
        self.bot = SimpleNamespace(http=self.http, user=SimpleNamespace(id=777))

    async def test_update_profile_patches_fields_and_saves_cdn_logo_url(self):
        with patch("bot_profile.read_json", return_value={}), patch("bot_profile.write_json") as save:
            service = bot_profile.BotProfileService(self.bot)
            saved = await service.update_profile(
                111,
                nick="Servidor Uno Bot",
                bio="Bot oficial del Servidor Uno",
                avatar_bytes=PNG_BYTES,
                banner_bytes=JPEG_BYTES,
                footer_text="© Servidor Uno 2026",
                actor_id=999,
            )

        self.http.request.assert_awaited_once()
        route, kwargs = self.http.request.call_args.args[0], self.http.request.call_args.kwargs
        self.assertEqual(route.method, "PATCH")
        self.assertEqual(route.path, "/guilds/{guild_id}/members/@me")
        self.assertEqual(route.guild_id, 111)
        payload = kwargs["json"]
        self.assertEqual(payload["nick"], "Servidor Uno Bot")
        self.assertEqual(payload["bio"], "Bot oficial del Servidor Uno")
        self.assertTrue(payload["avatar"].startswith("data:image/png;base64,"))
        self.assertTrue(payload["banner"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("footer_text", payload)

        self.assertEqual(saved["nick"], "Servidor Uno Bot")
        self.assertEqual(saved["bio"], "Bot oficial del Servidor Uno")
        self.assertEqual(saved["footer_text"], "© Servidor Uno 2026")
        self.assertEqual(
            saved["logo_url"],
            "https://cdn.discordapp.com/guilds/111/users/777/avatars/hash_avatar_1.png",
        )
        self.assertTrue(saved["has_custom_avatar"])
        self.assertTrue(saved["has_custom_banner"])
        self.assertEqual(saved["updated_by"], 999)
        save.assert_called_once()

    async def test_footer_only_update_skips_discord_patch(self):
        with patch("bot_profile.read_json", return_value={}), patch("bot_profile.write_json") as save:
            service = bot_profile.BotProfileService(self.bot)
            saved = await service.update_profile(111, footer_text="© Mi Comunidad", actor_id=10)

        self.http.request.assert_not_awaited()
        self.assertEqual(saved["footer_text"], "© Mi Comunidad")
        save.assert_called_once()

    async def test_partial_update_keeps_other_guilds_and_fields_intact(self):
        initial = {
            "111": {"nick": "Bot Uno", "bio": "Bio Uno", "has_custom_avatar": True},
            "222": {"nick": "Bot Dos", "bio": "Bio Dos"},
        }
        with patch("bot_profile.read_json", return_value=initial), patch("bot_profile.write_json"):
            service = bot_profile.BotProfileService(self.bot)
            await service.update_profile(111, nick="Bot Uno Editado", actor_id=42)

        payload = self.http.request.call_args.kwargs["json"]
        self.assertEqual(payload, {"nick": "Bot Uno Editado"})
        self.assertEqual(service.get_guild_profile(111)["nick"], "Bot Uno Editado")
        self.assertEqual(service.get_guild_profile(111)["bio"], "Bio Uno")
        self.assertEqual(service.get_guild_profile(222)["nick"], "Bot Dos")

    async def test_update_profile_requires_at_least_one_field(self):
        with patch("bot_profile.read_json", return_value={}):
            service = bot_profile.BotProfileService(self.bot)
            with self.assertRaises(ValueError):
                await service.update_profile(111)
        self.http.request.assert_not_awaited()

    async def test_reset_profile_single_field_and_all(self):
        initial = {
            "111": {
                "nick": "Bot Uno",
                "bio": "Bio Uno",
                "footer_text": "© Bot Uno",
                "logo_url": "https://cdn.discordapp.com/guilds/111/users/777/avatars/abc.png",
                "has_custom_avatar": True,
                "has_custom_banner": True,
            }
        }
        with patch("bot_profile.read_json", return_value=initial), patch("bot_profile.write_json"):
            service = bot_profile.BotProfileService(self.bot)
            await service.reset_profile(111, "footer", actor_id=7)
            self.http.request.assert_not_awaited()
            self.assertIsNone(service.get_guild_profile(111)["footer_text"])

            await service.reset_profile(111, "logo", actor_id=7)
            self.assertEqual(self.http.request.call_args.kwargs["json"], {"avatar": None})
            self.assertFalse(service.get_guild_profile(111)["has_custom_avatar"])
            self.assertIsNone(service.get_guild_profile(111)["logo_url"])
            self.assertEqual(service.get_guild_profile(111)["nick"], "Bot Uno")

            await service.reset_profile(111, "todo", actor_id=7)
            self.assertEqual(
                self.http.request.call_args.kwargs["json"],
                {"nick": None, "bio": None, "avatar": None, "banner": None},
            )
            profile = service.get_guild_profile(111)
            self.assertIsNone(profile["nick"])
            self.assertIsNone(profile["bio"])
            self.assertIsNone(profile["footer_text"])
            self.assertIsNone(profile["logo_url"])
            self.assertFalse(profile["has_custom_avatar"])
            self.assertFalse(profile["has_custom_banner"])

    def test_setup_registers_perfil_bot_command_group(self):
        intents = discord.Intents.none()
        client = discord.Client(intents=intents)
        tree = discord.app_commands.CommandTree(client)
        fake_bot = SimpleNamespace(http=self.http, tree=tree)
        with patch("bot_profile.read_json", return_value={}):
            bot_profile.setup(fake_bot)
        command = tree.get_command("perfil_bot")
        self.assertIsNotNone(command)
        subcommands = {cmd.name for cmd in command.commands}
        self.assertEqual(subcommands, {"configurar", "ver", "restablecer"})


class MultiServerBrandingTests(unittest.TestCase):
    def setUp(self):
        self.token = common.current_guild_id.set(None)
        common.invalidate_guild_profiles_cache()

    def tearDown(self):
        common.current_guild_id.reset(self.token)
        common.invalidate_guild_profiles_cache()

    def test_studio_embed_adapts_name_footer_and_logo_per_guild(self):
        profiles = {
            "200": {
                "nick": "NovaCraft",
                "logo_url": "https://cdn.discordapp.com/guilds/200/users/777/avatars/nova.png",
            },
            "300": {
                "nick": "SkyRealm",
                "footer_text": "© SkyRealm Network",
            },
        }
        with patch("common.read_json", return_value=profiles):
            # Server 200: custom nick + logo, auto footer
            embed_200 = common.StudioEmbed(
                guild_id=200,
                title="Elyxium Studio - Comandos",
                description="Bienvenido a ELYXIUM STUDIO y a la comunidad de Elyxium Studio.",
            )
            embed_200.add_field(name="Info de Elyxium Studio", value="Únete a 𝙴𝙻𝚈𝚇𝙸𝚄𝙼 𝚂𝚃𝚄𝙳𝙸𝙾")
            data_200 = embed_200.to_dict()

            self.assertIn("NovaCraft - Comandos", data_200["title"])
            self.assertNotIn("Elyxium", data_200["title"])
            self.assertIn("NOVACRAFT", data_200["description"])
            self.assertIn("NovaCraft", data_200["description"])
            self.assertNotIn("Elyxium", data_200["description"])
            self.assertIn("NovaCraft", data_200["fields"][0]["name"])
            self.assertIn(common.to_monospace_text("NOVACRAFT"), data_200["fields"][0]["value"])
            self.assertEqual(data_200["footer"]["text"], "© NovaCraft Copyright 2026")
            self.assertEqual(
                data_200["footer"]["icon_url"],
                "https://cdn.discordapp.com/guilds/200/users/777/avatars/nova.png",
            )
            # Original embed fields remain unmutated
            self.assertEqual(embed_200.title, "Elyxium Studio - Comandos")

            # Server 300: custom nick + custom explicit footer, default logo
            embed_300 = common.StudioEmbed(guild_id=300, title=None)
            data_300 = embed_300.to_dict()
            self.assertIn(common.to_monospace_text("SKYREALM"), data_300["title"])
            self.assertEqual(data_300["footer"]["text"], "© SkyRealm Network")
            self.assertEqual(data_300["footer"]["icon_url"], common.BRAND_LOGO)

            # Unconfigured server 999 keeps default Elyxium Studio branding
            embed_999 = common.StudioEmbed(guild_id=999, title="Elyxium Studio - Comandos")
            data_999 = embed_999.to_dict()
            self.assertIn("Elyxium Studio - Comandos", data_999["title"])
            self.assertEqual(data_999["footer"]["text"], common.BRAND_FOOTER)
            self.assertEqual(data_999["footer"]["icon_url"], common.BRAND_LOGO)

    def test_context_var_brands_existing_modules_automatically(self):
        profiles = {
            "200": {
                "nick": "NovaCraft",
                "logo_url": "https://cdn.discordapp.com/guilds/200/users/777/avatars/nova.png",
            }
        }
        with patch("common.read_json", return_value=profiles):
            token = common.current_guild_id.set(200)
            try:
                mc = minecraft_info.build_server_embed().to_dict()
                wl, _, _ = whitelist.render_panel({})
                wl_data = wl.to_dict()
                sug = suggestions.render_panel().to_dict()
                faq = general_embeds.build_faq().to_embed().to_dict()
            finally:
                common.current_guild_id.reset(token)

            user = SimpleNamespace(id=1, mention="<@1>", display_name="Alex")
            guild = SimpleNamespace(id=200, name="NovaCraft")
            cap = captcha.build_captcha_embed(user, guild, {"code": "XYZ123"}).to_dict()

            for rendered in (mc, wl_data, sug, faq, cap):
                self.assertEqual(rendered["footer"]["text"], "© NovaCraft Copyright 2026")
                self.assertEqual(
                    rendered["footer"]["icon_url"],
                    "https://cdn.discordapp.com/guilds/200/users/777/avatars/nova.png",
                )

            self.assertIn(common.to_monospace_text("NOVACRAFT"), mc["title"])
            self.assertIn(common.to_monospace_text("NOVACRAFT"), wl_data["title"])
            self.assertIn("NOVACRAFT", wl_data["description"])
            self.assertIn("NOVACRAFT", sug["description"])
            self.assertIn("NOVACRAFT", faq["description"])


if __name__ == "__main__":
    unittest.main()
