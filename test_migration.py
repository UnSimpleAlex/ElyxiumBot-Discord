import unittest
from types import SimpleNamespace
from unittest.mock import patch

import discord

import common
import migration
import ticket


def _fake_role(role_id, name, default=False):
    return SimpleNamespace(id=role_id, name=name, is_default=lambda: default)


def _fake_channel(channel_id, name):
    return SimpleNamespace(id=channel_id, name=name)


class _FakeEmoji:
    def __init__(self, emoji_id, name, animated=False):
        self.id = emoji_id
        self.name = name
        self.animated = animated

    def __str__(self):
        prefix = "a" if self.animated else ""
        return f"<{prefix}:{self.name}:{self.id}>"


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.token = common.current_guild_id.set(None)
        common.invalidate_guild_profiles_cache()

    def tearDown(self):
        common.current_guild_id.reset(self.token)
        common.invalidate_guild_profiles_cache()

    def test_build_id_maps_and_remap_text(self):
        source = SimpleNamespace(
            roles=[
                _fake_role(1, "@everyone", default=True),
                _fake_role(10, "Soporte"),
                _fake_role(11, "Usuario"),
            ],
            channels=[
                _fake_channel(100, "reglas"),
                _fake_channel(101, "soporte-tickets"),
            ],
            emojis=[
                _FakeEmoji(1000, "escudo"),
                _FakeEmoji(1001, "fuego", animated=True),
            ],
        )
        dest = SimpleNamespace(
            roles=[
                _fake_role(2, "@everyone", default=True),
                _fake_role(20, "soporte"),
                _fake_role(21, "OtroRol"),
            ],
            channels=[
                _fake_channel(200, "REGLAS"),
                _fake_channel(201, "general"),
            ],
            emojis=[
                _FakeEmoji(2000, "escudo"),
                _FakeEmoji(2001, "fuego", animated=True),
            ],
        )

        maps = migration.build_id_maps(source, dest)
        self.assertEqual(maps["roles"], {10: 20})
        self.assertEqual(maps["channels"], {100: 200})
        self.assertEqual(
            maps["emojis"],
            {1000: "<:escudo:2000>", 1001: "<a:fuego:2001>"},
        )

        text = "Lee <#100> y contacta a <@&10> o <@&11> con <:escudo:1000> y <a:fuego:1001>"
        remapped = migration.remap_text(text, maps)
        self.assertEqual(
            remapped,
            "Lee <#200> y contacta a <@&20> o <@&11> con <:escudo:2000> y <a:fuego:2001>",
        )

    def test_clone_embed_applies_hydra_branding_and_remaps_ids(self):
        profiles = {
            "500": {
                "nick": "Hydra Studio",
                "logo_url": "https://cdn.discordapp.com/guilds/500/users/99/avatars/hydra.png",
            }
        }
        id_maps = {
            "roles": {10: 20},
            "channels": {100: 200},
            "emojis": {1000: "<:escudo:2000>"},
        }
        src_embed = discord.Embed(
            title="<:escudo:1000> 𝚁𝙴𝙶𝙻𝙰𝚂 · 𝙴𝙻𝚈𝚇𝙸𝚄𝙼 𝚂𝚃𝚄𝙳𝙸𝙾",
            description="Bienvenido a **ELYXIUM STUDIO**. Revisa <#100> y pide ayuda a <@&10>.",
            color=0x26B99A,
        )
        src_embed.add_field(
            name="Comunidad de Elyxium Studio",
            value="Soporte oficial en <#100>",
            inline=False,
        )
        src_embed.set_image(url="https://example.com/banner.png")

        with patch("common.read_json", return_value=profiles):
            cloned = migration.clone_embed_for_guild(src_embed, 500, id_maps)
            data = cloned.to_dict()

        self.assertIn("<:escudo:2000>", data["title"])
        self.assertIn(common.to_monospace_text("HYDRA STUDIO"), data["title"])
        self.assertNotIn("Elyxium", data["title"])
        self.assertIn("HYDRA STUDIO", data["description"])
        self.assertIn("<#200>", data["description"])
        self.assertIn("<@&20>", data["description"])
        self.assertIn("Hydra Studio", data["fields"][0]["name"])
        self.assertIn("<#200>", data["fields"][0]["value"])
        self.assertEqual(data["footer"]["text"], "© Hydra Studio Copyright 2026")
        self.assertEqual(
            data["footer"]["icon_url"],
            "https://cdn.discordapp.com/guilds/500/users/99/avatars/hydra.png",
        )
        self.assertEqual(data["image"]["url"], "https://example.com/banner.png")

    def test_match_text_channels(self):
        src = SimpleNamespace(
            text_channels=[
                _fake_channel(1, "reglas"),
                _fake_channel(2, "solo-origen"),
                _fake_channel(3, "✅・verifícate"),
                _fake_channel(4, "📜┃normas"),
            ]
        )
        dst = SimpleNamespace(
            text_channels=[
                _fake_channel(10, "REGLAS"),
                _fake_channel(20, "solo-destino"),
                _fake_channel(30, "🔐┃verificate"),
                _fake_channel(40, "📜-normas"),
            ]
        )
        pairs = migration.match_text_channels(src, dst)
        self.assertEqual([(a.id, b.id) for a, b in pairs], [(1, 10), (3, 30), (4, 40)])

    def test_per_guild_ticket_settings_fallback_and_override(self):
        with patch.dict(ticket.ticket_guild_settings, {}, clear=True), \
             patch("ticket.read_json", return_value={}), \
             patch("ticket.write_json") as save:
            updated = ticket.set_guild_ticket_settings(
                500,
                support_role_id=777,
                ticket_category_id=888,
                transcript_channel_id=999,
            )
            self.assertEqual(updated, {
                "support_role_id": 777,
                "ticket_category_id": 888,
                "transcript_channel_id": 999,
            })
            save.assert_called_once()
            self.assertEqual(ticket.get_guild_ticket_settings(500)["support_role_id"], 777)

    def test_build_updated_banner_embeds_preserves_content_and_replaces_image(self):
        first = discord.Embed(title="Embed 1", description="Texto 1")
        second = discord.Embed(title="Embed 2", description="Texto 2", color=0x2ECC71)
        second.add_field(name="Campo", value="Valor")
        second.set_image(url="https://old.example.com/old.png")

        updated = migration.build_updated_banner_embeds([first, second], "banner.png", 500)
        self.assertEqual(len(updated), 2)
        self.assertIsNone(updated[0].image.url)
        self.assertEqual(updated[1].image.url, "attachment://banner.png")
        self.assertEqual(updated[1].title, "Embed 2")
        self.assertEqual(updated[1].fields[0].name, "Campo")

    def test_per_guild_banner_override_and_fallback(self):
        profiles = {
            "500": {
                "nick": "Hydra Studio",
                "banners": {"whitelist": "https://cdn.discordapp.com/attachments/1/2/hydra_wl.png"},
            }
        }
        with patch("common.read_json", return_value=profiles):
            self.assertEqual(
                common.get_guild_banner(500, "whitelist", "https://default.png"),
                "https://cdn.discordapp.com/attachments/1/2/hydra_wl.png",
            )
            self.assertEqual(
                common.get_guild_banner(500, "sugerencias", "https://default.png"),
                "https://default.png",
            )
            self.assertEqual(
                common.get_guild_banner(999, "whitelist", "https://default.png"),
                "https://default.png",
            )

    def test_setup_registers_migrar_group_and_actualizar_banner(self):
        intents = discord.Intents.none()
        client = discord.Client(intents=intents)
        tree = discord.app_commands.CommandTree(client)
        fake_bot = SimpleNamespace(tree=tree, get_guild=lambda _id: None)
        migration.setup(fake_bot)
        cmd = tree.get_command("migrar")
        self.assertIsNotNone(cmd)
        self.assertEqual(
            {c.name for c in cmd.commands},
            {"emojis", "embeds", "ajustes_tickets", "paneles", "todo"},
        )
        banner_cmd = tree.get_command("actualizar_banner")
        self.assertIsNotNone(banner_cmd)

        for top_cmd in tree.get_commands():
            self.assertLessEqual(len(top_cmd.description), 100)
            if isinstance(top_cmd, discord.app_commands.Group):
                for sub in top_cmd.commands:
                    self.assertLessEqual(len(sub.description), 100)
                    for param in sub.parameters:
                        self.assertLessEqual(len(param.description), 100)
            else:
                for param in top_cmd.parameters:
                    self.assertLessEqual(len(param.description), 100)


if __name__ == "__main__":
    unittest.main()
