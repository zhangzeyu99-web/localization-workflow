"""Synthetic comparisons only; no project strings, fonts or network required."""
import unittest
import unicodedata

from utils.ui_fit_risk import fit_risk


class FitRiskTest(unittest.TestCase):
    def test_layout_role_and_source_are_independent(self):
        args = ("菜单", "Open options", "en")
        self.assertEqual(fit_risk(*args, "control", "fixed"), ["ui_wide"])
        self.assertEqual(fit_risk(*args, "control"), [])
        self.assertEqual(fit_risk(*args, "badge"), ["ui_wide"])
        self.assertEqual(fit_risk(*args, "name", "fixed"), [])
        self.assertEqual(fit_risk(*args, "badge", "flexible"), [])
        self.assertEqual(fit_risk("打开选项菜单", args[1], "en", "control", "fixed"), [])
        self.assertEqual(fit_risk("确认", "Confirm", "en", "control", "fixed"), [])

    def test_no_button_assumptions_for_prose_or_unknown_usage(self):
        args = ("灯", "Turn on all the lights in the hall", "en")
        for role in ("story", "notice", "profile", "rule", "commerce", "art", "unknown"):
            self.assertEqual(fit_risk(*args, role, "fixed"), [])
        for role in ("title", "general"):
            self.assertEqual(fit_risk(*args, role), [])
            self.assertEqual(fit_risk(*args, role, "fixed"), ["ui_wide"])
        self.assertEqual(fit_risk("", args[1], "en", "badge"), [])
        self.assertEqual(fit_risk("灯", "  ", "en", "badge"), [])

    def test_glyphs_not_code_point_count(self):
        def check(target):
            return fit_risk("窄", target, "vi", "control")

        self.assertEqual(check("i" * 9), [])
        self.assertEqual(check("W" * 9), ["ui_wide", "ui_unbreakable"])
        self.assertEqual(check("ｉ" * 9), ["ui_wide", "ui_unbreakable"])
        word = "Điều tiết"
        self.assertEqual(check(word), [])
        self.assertEqual(check(unicodedata.normalize("NFD", word)), check(word))
        self.assertEqual(check("i\u0301" * 13), [])
        self.assertEqual(check("\U0001f469\u200d\U0001f4bb" * 4), [])

    def test_markup_does_not_consume_space_or_offer_a_word_break(self):
        label = "<outline color=<@1>><color=#abcdef>[b]Go[/b]</color></outline>"
        self.assertEqual(fit_risk("走", label, "en", "badge"), [])
        wide = "Broad<b>casting</b>Station"
        self.assertEqual(fit_risk("[color=#f0f0f0]台[/color]", wide, "en", "control"),
                         ["ui_wide", "ui_unbreakable"])
        self.assertEqual(fit_risk("台", "BroadcastingStation", "en", "control"),
                         fit_risk("台", wide, "en", "control"))
        self.assertIn("ui_wide", fit_risk("台", "#{gold,BroadcastingStation}", "en", "control"))

    def test_variable_pressure_depends_on_visible_context(self):
        for token in ("{0}", "{total_coin_count}", "%d", "%1$d", "<@2>", "[2]", "##2"):
            with self.subTest(token=token):
                self.assertEqual(fit_risk("余额 " + token, "Coins: " + token, "en", "control", "fixed"),
                                 ["ui_variable"])
                self.assertEqual(fit_risk("余额 " + token, "+ " + token, "en", "control", "fixed"), [])
        for token in ("{player_name}", "%s", "%1$s"):
            self.assertEqual(fit_risk("嗨 " + token, "Hi " + token, "en", "control"), ["ui_variable"])
        self.assertEqual(fit_risk("每周上限 {0}/{1}", "Weekly cap {0}/{1}", "en", "counter"), [])

    def test_breaks_and_width_are_line_based(self):
        for sep in ("\n", "\r\n", r"\n", r"\r\n", "&#10;", "<br />"):
            label = "Start" + sep + "again"
            with self.subTest(sep=sep):
                self.assertEqual(fit_risk("重试", label, "en", "control", "fixed"), ["ui_break"])
                self.assertEqual(fit_risk("重新\n开始", label, "en", "control", "fixed"), [])
        self.assertEqual(fit_risk("重新\n开始", "Start all over again\nNow", "en", "control"), ["ui_wide"])

    def test_wrap_opportunities(self):
        def check(text):
            return fit_risk("高", text, "pt-PT", "control")

        for separator in (" ", "-", "\u200b"):
            self.assertEqual(check("Grande" + separator + "Prisma"), ["ui_wide"])
        self.assertIn("ui_unbreakable", check("Grande\u00a0Prisma"))
        self.assertEqual(fit_risk("高", "ブルークリスタル", "ja", "control"), ["ui_wide"])
        self.assertEqual(fit_risk("高", "เริ่มการทดสอบอีกครั้ง", "th-TH", "control"), ["ui_wide"])
