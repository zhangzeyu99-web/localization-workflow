import unittest

from utils.text_normalize import extract_vars, normalize_english_punctuation, strip_tags_and_vars


class EnglishPunctuationNormalizationTests(unittest.TestCase):
    def test_preserves_time_ratio_and_url_colons(self):
        self.assertEqual(normalize_english_punctuation("Event starts at 10:00"), "Event starts at 10:00")
        self.assertEqual(normalize_english_punctuation("Use a 16:9 layout"), "Use a 16:9 layout")
        self.assertEqual(normalize_english_punctuation("https://example.com"), "https://example.com")

    def test_still_spaces_label_colons_and_list_punctuation(self):
        self.assertEqual(normalize_english_punctuation("Status:ready,continue;now"), "Status: ready, continue; now")


class RichTextMacroTests(unittest.TestCase):
    def test_nested_key_and_adjacent_macros(self):
        text = "甲#{a{y,z},奖励,{0}}#L{doc,查看}乙"
        self.assertEqual(strip_tags_and_vars(text), "甲 奖励, 查看 乙")
        self.assertEqual(extract_vars(text), ["#{a{y,z}}", "{0}", "#L"])

    def test_unclosed_outer_macro_keeps_valid_inner_link(self):
        text = "#{bad,外层#L{link,领取}尾"
        self.assertEqual(strip_tags_and_vars(text), "#{bad,外层 领取 尾")
        self.assertEqual(extract_vars(text), ["#{bad}", "#L"])

    def test_fullwidth_braces_escapes_and_case(self):
        text = r"文#L｛link,🪁｝\n#{k,｛0｝}#l{x,忽略}"
        self.assertEqual(strip_tags_and_vars(text), "文 🪁 #l")
        self.assertEqual(extract_vars(text), ["#L", "#{k}", "{0}"])


if __name__ == "__main__":
    unittest.main()
