# -*- coding: utf-8 -*-
"""译文解析回归：小模型坏 JSON 与提示词回显必须按失败处理，不得污染记录。"""
import unittest

import translator as TR


class WindowQuoteRecoveryTests(unittest.TestCase):
    def test_chinese_quotes_are_repaired(self):
        # 模型把 JSON 引号写成 “”：形状正确时应当恢复，而不是整批失败
        raw = '{"translations": ["嗯。”, "那个”]}'
        self.assertEqual(TR.OpenAICompatProvider._parse(raw, 2), ["嗯。", "那个"])

    def test_nested_arrays_are_flattened(self):
        raw = '{"translations": [["嗯。"], ["那个"]]}'
        self.assertEqual(TR.OpenAICompatProvider._parse(raw, 2), ["嗯。", "那个"])

    def test_count_mismatch_still_fails(self):
        raw = '{"translations": ["只有一条"]}'
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(raw, 3)


class CorruptedBatchTests(unittest.TestCase):
    # 现场样本：批量时 1.8B 把每条各包一层数组，还回吐了 ctx 键
    BROKEN = ('{"translations": ["嗯。”], ["那个”， "哇。这是与 Sonos 相关还是内部原因？'
              '看起来是挂着的。”], "ctx": ["所以这里有关于抽屉的东西。", "我在处理内部"]}')

    def test_corrupted_batch_raises_instead_of_returning_garbage(self):
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(self.BROKEN, 3)

    def test_corrupted_batch_never_leaks_into_single_path(self):
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(self.BROKEN, 1, single=True)


class PromptEchoTests(unittest.TestCase):
    ECHO = ("硬规则：数字、单位、型号、代号、缩写、人名、公司名原样保留不改写；"
            "已是目标语原样返回；口语简短自然；只输出译文纯文本，不加引号、解释或说话人。")
    # 模型把规则句压缩改写后回吐：字面标记不再命中，靠与提示词的长段重合判定
    CONDENSED = "数字、单位、型号、代号、缩写、人名、公司名原样保留；口语简短自然；仅输出纯文本。"

    def test_echo_in_single_path_fails(self):
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(self.ECHO, 1, single=True)

    def test_echo_wrapped_in_json_fails(self):
        raw = '{"translations": ["' + self.ECHO + '"]}'
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(raw, 1, single=True)

    def test_condensed_echo_is_caught_by_overlap(self):
        sys_prompt = "硬规则：" + self.ECHO
        with self.assertRaises(TR.TransientError):
            TR.OpenAICompatProvider._parse(self.CONDENSED, 1, single=True, prompt=sys_prompt)

    def test_normal_short_translation_is_not_flagged(self):
        sys_prompt = "硬规则：" + self.ECHO
        self.assertEqual(
            TR.OpenAICompatProvider._parse("这是与 Sonos 相关的还是内部问题？", 1,
                                           single=True, prompt=sys_prompt),
            ["这是与 Sonos 相关的还是内部问题？"])


class BareFragmentTests(unittest.TestCase):
    def test_single_function_words_are_fragments(self):
        for text in ("The", "and", "We", "so", "IS", "the."):
            self.assertTrue(TR.is_bare_fragment(text), text)

    def test_real_utterances_are_not_fragments(self):
        # 缩略式与语气词模型能译出（that's→那样、Yeah.→是的），不按碎片跳过
        for text in ("Yeah.", "Okay.", "that's", "The door is open.", "Sonos", "我们", "No"):
            self.assertFalse(TR.is_bare_fragment(text), text)


class SinglePathTests(unittest.TestCase):
    def test_plain_text_passes_through(self):
        self.assertEqual(TR.OpenAICompatProvider._parse("嗯？", 1, single=True), ["嗯？"])

    def test_json_wrapper_is_unwrapped(self):
        raw = '{"translations": ["这是与 Sonos 相关的还是内部问题？"]}'
        self.assertEqual(TR.OpenAICompatProvider._parse(raw, 1, single=True),
                         ["这是与 Sonos 相关的还是内部问题？"])


class TersePromptTests(unittest.TestCase):
    def setUp(self):
        self.cfg = TR.Config()
        self.provider = TR.OpenAICompatProvider(self.cfg)

    def test_terse_input_gets_minimal_prompt(self):
        sys_text = self.provider._sys_prompt("zh", "en", single=True, terms=[], brief=True)
        self.assertNotIn("硬规则", sys_text)
        self.assertLess(len(sys_text), 60)

    def test_full_prompt_kept_for_normal_input(self):
        sys_text = self.provider._sys_prompt("zh", "en", single=True, terms=[])
        self.assertIn("硬规则", sys_text)

    def test_terse_detection(self):
        self.assertTrue(TR.is_terse_utterance("That's"))
        self.assertTrue(TR.is_terse_utterance("So the"))
        self.assertFalse(TR.is_terse_utterance("The door is open."))


if __name__ == "__main__":
    unittest.main()
