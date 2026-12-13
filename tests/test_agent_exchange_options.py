"""Tests of the option detection and the answer text of the exchange page. No server, no database."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock
from typing import Dict, List, Optional, Sequence, Tuple

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "agent-exchange" / "post-template" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_exchange_options as opt  # noqa: E402


def groups_of(text: str) -> Tuple[opt.Group, ...]:
    return opt.detect(text).groups


def letters(group: opt.Group) -> List[str]:
    return [o.letter for o in group.options]


def labels(group: opt.Group) -> List[str]:
    return [o.label for o in group.options]


def texts_of(text: str) -> List[str]:
    """The text parts that show something, without their surrounding blank lines."""
    return [p.markdown.strip() for p in opt.detect(text).parts if isinstance(p, opt.TextPart) and p.markdown.strip()]


def make(key: Optional[str], letters_: Sequence[str], multiple: bool = False, parent: Optional[str] = None) -> opt.Group:
    return opt.Group(key, "", tuple(opt.Option(c, c, False) for c in letters_), multiple, parent)


class PreparationTests(unittest.TestCase):
    def test_front_matter_bom_crlf_and_title_are_not_searched(self) -> None:
        text = "﻿---\r\nid: Q1\r\n---\r\n# a) Title b) not options\r\n\r\n1. **Topic:** a) x · b) y\r\n"
        found = groups_of(text)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].key, labels(found[0])), ("1", ["x", "y"]))
        self.assertEqual(groups_of("# a) one b) two\n"), ())

    def test_only_text_before_the_last_answer_label_is_searched(self) -> None:
        text = ("# T\n\n1. **First:** a) x · b) y\n\n**Antwort:**\n2. **Second:** a) p · b) q\n**Answer:**\n"
                "3. **Third:** a) 1 · b) 2\n")
        self.assertEqual([g.key for g in groups_of(text)], ["1", "2"])  # only the last label counts
        self.assertEqual(texts_of("# T\n\nplain\n\n**Antwort:**\nold"), ["# T\n\nplain"])

    def test_answer_label_forms_agree_with_the_display(self) -> None:
        from agent_exchange_markdown import cut_answer_label
        for label in ("**Antwort (A/B):** x", "- **Antwort:**", "Antwort: x", "Answer:", "   **Answer:**"):
            text = f"# T\n\n1. **First:** a) x · b) y\n{label}\n2. **Other:** a) p · b) q\n"
            self.assertEqual([g.key for g in groups_of(text)], ["1"], label)
            self.assertNotIn("Other", cut_answer_label(text), label)
        for kept in ("    **Answer:**", "**Answers:** no", "see Antwort: x"):  # code, other word, not at line start
            text = f"# T\n\n{kept}\n2. **Other:** a) p · b) q\n"
            self.assertEqual([g.key for g in groups_of(text)], ["2"], kept)
        fenced = "# T\n\n```\n**Answer:**\n```\n2. **Other:** a) p · b) q\n"
        self.assertEqual(len(groups_of(fenced)), 1)

    def test_code_and_quotes_are_shown_but_not_searched(self) -> None:
        fence = "# T\n\n```\n1. **A:** a) x · b) y\n- a) p\n- b) q\n```\n"
        indented = "# T\n\nText\n\n    - a) p\n    - b) q\n    1. **A:** a) x · b) y\n"
        quoted = "# T\n\n> 1. **A:** a) x · b) y\n> - a) p\n> - b) q\n"
        for text in (fence, indented, quoted):
            detection = opt.detect(text)
            self.assertEqual(detection.groups, (), text)
            self.assertEqual(len(detection.parts), 1)
            self.assertEqual(detection.parts[0], opt.TextPart(text))  # shown as it was

    def test_a_list_item_with_continuation_after_a_blank_line_is_one_logical_line(self) -> None:
        text = "# T\n\n1. **Topic**\n\n   - a) x\n\n   - b) y\n\n2. **Next** a) p · b) q\n"
        found = groups_of(text)
        self.assertEqual([(g.key, letters(g)) for g in found], [("1", ["a", "b"]), ("2", ["a", "b"])])
        self.assertEqual(texts_of(text), ["# T"])  # the consumed lines are gone


class MarkerTests(unittest.TestCase):
    def one(self, line: str) -> opt.Group:
        found = groups_of(f"# T\n\n{line}\n")
        self.assertEqual(len(found), 1, line)
        return found[0]

    def test_each_marker_form(self) -> None:
        forms = ["1. **T:** **a:** x **b (note):** y", "1. **T:** **a)** x **b)** y", "1. **T:** **a) x** **b) y**",
                 "1. **T:** **a** — x · **b** - y", "1. **T:** a) x · b) y", "1. **T:** (a) x ; (b) y",
                 "1. **T:** a) x | b) y", "1. **T:** x: a) x : b) y", "1. **T:** **a**: x **b**: y",
                 "- A: x\n  - B: y"]
        for line in forms:
            group = self.one(line)
            self.assertEqual(letters(group), ["a", "b"] if "A:" not in line else ["A", "B"], line)
            self.assertEqual(labels(group), ["x", "y"], line)

    def test_unbolded_colon_marker_only_after_a_list_dash(self) -> None:
        self.assertEqual(groups_of("# T\n\nText A: x B: y\n"), ())
        self.assertEqual(groups_of("# T\n\n1. **T:** A: x B: y\n"), ())
        self.assertEqual(len(groups_of("# T\n\n- A: x\n- B: y\n")), 1)

    def test_digits_are_no_options_and_the_sequence_has_no_gap(self) -> None:
        self.assertEqual(groups_of("# T\n\n1. **T:** 1) x · 2) y\n"), ())
        group = self.one("1. **T:** a) x · b) y · d) not next · c) z")
        self.assertEqual(letters(group), ["a", "b", "c"])
        self.assertEqual(labels(group), ["x", "y · d) not next", "z"])  # the letter that breaks the sequence is text
        self.assertEqual(groups_of("# T\n\n1. **T:** b) x · c) y\n"), ())
        self.assertEqual(groups_of("# T\n\n1. **T:** a) only one\n"), ())
        self.assertEqual(letters(self.one("1. **T:** A) x · B) y · C) z")), ["A", "B", "C"])

    def test_labels_are_trimmed_of_separators_and_stray_asterisks(self) -> None:
        group = self.one("1. **T:** a) — x · ; b) *y* ** ")
        self.assertEqual(labels(group), ["x", "*y*"])

    def test_option_markers_inside_inline_code_are_ignored(self) -> None:
        self.assertEqual(groups_of("# T\n\n1. **T:** `a) x` · `b) y`\n"), ())


class FormTests(unittest.TestCase):
    def test_one_line_form_label_and_key(self) -> None:
        group = groups_of("# T\n\n1. **Which topic?** a) x · b) y\n")[0]
        self.assertEqual((group.key, group.label), ("1", "**Which topic?**"))
        group = groups_of("# T\n\n- **L1:** a) x · b) y\n")[0]
        self.assertEqual((group.key, group.label), ("L1", ""))  # a bare code is a key and no label
        group = groups_of("# T\n\nL2 Which way? a) x · b) y\n")[0]
        self.assertEqual((group.key, group.label), ("L2", "Which way?"))

    def test_list_item_with_indented_sub_items(self) -> None:
        text = "# T\n\n1. **Topic**\n   - a) x\n   - b) y\n2. **Other**\n   - a) p\n   - b) q\n"
        found = groups_of(text)
        self.assertEqual([(g.key, g.label, labels(g)) for g in found],
                         [("1", "**Topic**", ["x", "y"]), ("2", "**Other**", ["p", "q"])])

    def test_line_per_option_forms(self) -> None:
        for lines in ("- a) x\n- b) y", "a) x\nb) y", "- **a** — x\n- **b** — y", "- a) x\n\n- b) y", "- **a:** x\n- **b:** y"):
            found = groups_of(f"# T\n\n{lines}\n")
            self.assertEqual([(letters(g), labels(g)) for g in found], [(["a", "b"], ["x", "y"])], lines)

    def test_a_run_of_option_lines_stops_at_other_text_or_at_a_fresh_a(self) -> None:
        text = "# T\n\n- a) x\n- b) y\nBetween\n- c) z\n- a) p\n- b) q\n- a) r\n- b) s\n- d) t\n"
        found = groups_of(text)
        self.assertEqual([letters(g) for g in found], [["a", "b"], ["a", "b"], ["a", "b"]])
        self.assertEqual([g.key for g in found], ["1", "2", "3"])
        self.assertIn("- c) z", texts_of(text)[1])  # a lone `c)` after other text stays text
        self.assertIn("- d) t", texts_of(text)[-1])  # a letter that breaks the sequence stays text

    def test_group_label_only_from_a_numbered_or_heading_like_line(self) -> None:
        cases = [("**4. Which way?**", "4", "**Which way?**"), ("1. Which way?", "1", "Which way?"),
                 ("2) Which way?", "2", "Which way?"), ("Frage 3: Which way", "3", "Which way"),
                 ("Question 5: Which way", "5", "Which way"), ("L1 Which way", "L1", "Which way"),
                 ("**Which way**", None, "**Which way**"), ("Which way?", None, "Which way?"),
                 ("Choose one:", None, "Choose one")]
        for heading, key, label in cases:
            found = groups_of(f"# T\n\n{heading}\n- a) x\n- b) y\n")
            self.assertEqual([(g.key, g.label) for g in found], [(key, label)], heading)
            self.assertEqual(texts_of(f"# T\n\n{heading}\n- a) x\n- b) y\n"), ["# T"], heading)
        plain = "# T\n\nJust some intro text\n- a) x\n- b) y\n"
        self.assertEqual(groups_of(plain)[0].label, "")
        self.assertIn("Just some intro text", texts_of(plain)[0])  # stays text
        self.assertEqual(groups_of("# T\n\n" + "x" * 305 + "?\n- a) x\n- b) y\n")[0].label, "")  # too long

    def test_options_line_is_dropped_and_an_explanation_joins_the_label(self) -> None:
        text = "# T\n\n**3. Which?**\n\nSome words.\n\n**Optionen:**\n- a) x\n- b) y\n"
        found = groups_of(text)
        self.assertEqual((found[0].key, found[0].label), ("3", "**Which?** Some words."))
        self.assertEqual(texts_of(text), ["# T"])
        text = "# T\n\n**Options:**\n- a) x\n- b) y\n"
        self.assertEqual((groups_of(text)[0].label, "Options" in "".join(texts_of(text))), ("", False))
        text = "# T\n\nIntro\n\n**Which?**\n\nExplained.\n\n- a) x\n- b) y\n"  # not numbered: no joining
        self.assertEqual(groups_of(text)[0].label, "")

    def test_a_numbered_unit_before_an_explanation_keeps_its_number(self) -> None:
        text = ("**1. Name**\n\nFree text.\n\n**3. DB**\n\nWelche nehmen wir?\n\n- a) SQLite\n- b) PG\n\n"
                "**5. Cache**\n\nZur Auswahl:\n\n- a) ja\n- b) nein")
        found = groups_of(text)
        self.assertEqual([(g.key, g.label, labels(g)) for g in found],
                         [("3", "**DB** Welche nehmen wir?", ["SQLite", "PG"]), ("5", "**Cache** Zur Auswahl", ["ja", "nein"])])
        self.assertEqual(texts_of(text), ["**1. Name**\n\nFree text."])

    def test_a_round_bracket_number_starts_a_list_item_like_a_dot_number(self) -> None:
        found = groups_of("# T\n\n1) **Topic**\n   - a) x\n   - b) y\n2) **Other** a) p · b) q\n")
        self.assertEqual([(g.key, g.label, labels(g)) for g in found],
                         [("1", "**Topic**", ["x", "y"]), ("2", "**Other**", ["p", "q"])])

    def test_parts_come_in_source_order(self) -> None:
        text = "# T\n\nIntro\n\n1. **One:** a) x · b) y\n\nMiddle\n\n- a) p\n- b) q\n\nEnd\n"
        parts = opt.detect(text).parts
        shape = [("text", p.markdown.strip()) if isinstance(p, opt.TextPart) else ("group", p.group.key) for p in parts]
        self.assertEqual(shape, [("text", "# T\n\nIntro"), ("group", "1"), ("text", "Middle"), ("group", "#2"),
                                 ("text", "End")])

    def test_a_paragraph_is_closed_by_a_table_a_rule_or_a_heading(self) -> None:
        self.assertEqual(len(groups_of("# T\n\nWhich? a) x\nor else b) y\n")), 1)  # the same lines joined: one group
        for closer in ("| t |", "---", "## h"):
            self.assertEqual(groups_of(f"# T\n\nWhich? a) x\n{closer}\nor else b) y\n"), (), closer)

    def test_indented_option_lines_without_a_list_item_are_read_as_one_line(self) -> None:
        text = "# T\n\nWhich one?\n\n  a) x\n  b) y\n"
        found = groups_of(text)
        self.assertEqual((found[0].label, labels(found[0])), ("", ["x", "y"]))  # the question line is no label
        self.assertIn("Which one?", texts_of(text)[0])

    def test_sub_options(self) -> None:
        text = "# T\n\n- **a) Topic A**\n  - a1) x\n  - a2) y\n- **b) Topic B**\n  - b1) p\n  - b2) q\n  - b3) r\n"
        found = groups_of(text)
        self.assertEqual([(g.key, g.label, letters(g)) for g in found],
                         [("a", "Topic A", ["a1", "a2"]), ("b", "Topic B", ["b1", "b2", "b3"])])
        nested = groups_of("# T\n\n1. **Question**\n   - **a) Topic A**\n     - a1) x\n     - a2) y\n")
        self.assertEqual([(g.key, letters(g)) for g in nested], [("a", ["a1", "a2"])])

    def test_the_same_sub_letter_under_several_parents_is_told_apart(self) -> None:
        text = ("# T\n\n1. **First**\n   - **a) X**\n     - a1) p\n     - a2) q\n"
                "2. **Second**\n   - **a) Y**\n     - a1) r\n     - a2) s\n")
        found = groups_of(text)
        self.assertEqual([(g.key, g.parent, letters(g)) for g in found], [("a", "1", ["a1", "a2"]), ("a", "2", ["a1", "a2"])])
        self.assertEqual(opt.compose(found, {0: ["a1"], 1: ["a2"]}, ""), "1 a1\n2 a2")
        back = opt.read_back(found, "1 a1\n2 a2\n\nwhy")
        self.assertEqual((back.picks, back.free_text), ({0: ("a1",), 1: ("a2",)}, "why"))
        unnumbered = ("# T\n\n1. **Topic:** a) x · b) y\n- **P**\n  - **a) X**\n    - a1) p\n    - a2) q\n"
                      "- **Q**\n  - **a) Y**\n    - a1) r\n    - a2) s\n")
        found = groups_of(unnumbered)
        self.assertEqual([(g.key, g.parent) for g in found], [("1", None), ("a", None), ("a", None)])
        self.assertEqual(opt.compose(found, {1: ["a1"], 2: ["a2"]}, "t"), "#2 a1\n#3 a2\n\nt")
        self.assertEqual(opt.read_back(found, "#2 a1\n#3 a2").picks, {1: ("a1",), 2: ("a2",)})
        self.assertEqual(opt.read_back(found, "a1\n#3 a2").picks, {})  # the bare letter is not enough here

    def test_multiple_choice_only_from_a_hint_in_the_label(self) -> None:
        for hint in ("mehrere möglich", "Mehrere wählbar", "Mehrfachauswahl", "multiple choice", "Select all that apply"):
            self.assertTrue(groups_of(f"# T\n\n1. **Topic ({hint}):** a) x · b) y\n")[0].multiple, hint)
        self.assertFalse(groups_of("# T\n\n1. **Topic:** a) x (mehrere möglich) · b) y\n")[0].multiple)
        self.assertTrue(groups_of("# T\n\n**2. Topic (mehrere möglich)**\n- a) x\n- b) y\n")[0].multiple)


class KeyTests(unittest.TestCase):
    def test_keys_by_number_code_count_and_position(self) -> None:
        self.assertEqual([g.key for g in groups_of("# T\n\n1. **Topic:** a) x · b) y\n")], ["1"])
        self.assertEqual([g.key for g in groups_of("# T\n\n- **Topic:** a) x · b) y\n")], [None])  # one, no number: no key
        two = "# T\n\n- **First:** a) x · b) y\n- **Second:** a) x · b) y\n"
        self.assertEqual([g.key for g in groups_of(two)], ["1", "2"])
        mixed = "# T\n\n- **First:** a) x · b) y\n- **L2:** a) x · b) y\n- **Third:** a) x · b) y\n"
        self.assertEqual([g.key for g in groups_of(mixed)], ["#1", "L2", "#3"])
        numbered = "# T\n\n**4. A?**\n- a) x\n- b) y\n\nFrage 7: B\n- a) x\n- b) y\n"
        self.assertEqual([g.key for g in groups_of(numbered)], ["4", "7"])


class RecommendationTests(unittest.TestCase):
    def test_recommended_forms(self) -> None:
        for label in ("x (Empfehlung)", "x *(Empfehlung: weil es einfach ist)*", "x empfohlen", "x (E)", "x recommended"):
            group = groups_of(f"# T\n\n1. **T:** a) other · b) {label}\n")[0]
            self.assertEqual([o.recommended for o in group.options], [False, True], label)
            self.assertIn(label.replace("*", ""), group.options[1].label.replace("*", ""))  # the wording stays
        for marker in ("**b (Empfehlung):** y", "**b (E):** y"):
            group = groups_of(f"# T\n\n1. **T:** **a:** x {marker}\n")[0]
            self.assertEqual([o.recommended for o in group.options], [False, True], marker)

    def test_a_recommendation_naming_a_letter_of_its_group_marks_that_letter(self) -> None:
        for tail in ("(Empfehlung: a)", "*(Empfehlung: a)*", "recommended: a", "empfohlen: A"):
            group = groups_of(f"# T\n\n1. **T:** a) x · b) y {tail}\n")[0]
            self.assertEqual([o.recommended for o in group.options], [True, False], tail)
        lines = groups_of("# T\n\n- a) x\n- b) y\n- c) z (Empfehlung: b)\n")[0]
        self.assertEqual([o.recommended for o in lines.options], [False, True, False])
        note = groups_of("# T\n\n1. **T:** **a:** x **b (Empfehlung: a):** y\n")[0]
        self.assertEqual([o.recommended for o in note.options], [True, False])
        other = groups_of("# T\n\n1. **T:** a) x · b) y (Empfehlung: z)\n")[0]  # no such letter: the option itself
        self.assertEqual([o.recommended for o in other.options], [False, True])

    def test_negated_forms_do_not_count(self) -> None:
        for label in ("y (keine Empfehlung)", "y nicht empfohlen", "y not recommended"):
            group = groups_of(f"# T\n\n1. **T:** a) x · b) {label}\n")[0]
            self.assertEqual([o.recommended for o in group.options], [False, False], label)


class FalseHitTests(unittest.TestCase):
    def test_mentions_stay_text(self) -> None:
        for line in ("Mit **a)** oder **b)** geht es weiter", "Wähle (a) oder (b)", "- a) x\n- b) und",
                     "- a)\n- b) y", "1. **T:** a) x · b) oder", "Pick a) sowie b) or c) x",
                     "Use a) first, then b) next, then a) again"):
            self.assertEqual(groups_of(f"# T\n\n{line}\n"), (), line)

    def test_a_numbered_unit_can_name_a_sibling_option(self) -> None:
        group = groups_of("# T\n\n1. **T:** **a)** x · **b)** wie **a)**, aber mehr\n")[0]
        self.assertEqual(labels(group), ["x", "wie **a)**, aber mehr"])

    def test_nothing_recognised_leaves_one_text_part(self) -> None:
        text = "# T\n\nPlain question?\n\n- one\n- two\n"
        detection = opt.detect(text)
        self.assertEqual(detection.parts, (opt.TextPart(text),))
        self.assertEqual(detection.groups, ())

    def test_the_marker_scan_copies_no_slice_of_the_marker_list(self) -> None:
        class NoSlices(list):
            def __getitem__(self, item):  # type: ignore[no-untyped-def]
                if isinstance(item, slice):
                    raise AssertionError("a slice of the marker list was copied")
                return super().__getitem__(item)

        real = opt._find_markers
        with mock.patch.object(opt, "_find_markers", lambda text: NoSlices(real(text))):
            self.assertEqual(opt.detect("# T\n\n" + "**a)** p " * 200).groups, ())
            self.assertEqual(len(opt.detect("# T\n\n- **a) X**\n  - a1) p\n  - a2) q\n").groups), 1)

    def test_big_input_is_read_in_linear_time(self) -> None:
        for piece in ("a) ", "**a** ", "- a) x\n", "(a) ", "`", "**", "  a) x\n", "1. **T:** a) x · "):
            text = "# T\n\n" + (piece * (50000 // len(piece) + 1))[:50000]
            start = time.monotonic()
            opt.detect(text)
            self.assertLess(time.monotonic() - start, 5, piece)


class ComposeTests(unittest.TestCase):
    def test_line_forms(self) -> None:
        groups = [make("1", "abc"), make("L1", "abc"), make("#3", "abc"), make(None, "abc"), make("a", ["a1", "a2"]),
                  make("2", "abc", True), make("L2", "abc", True), make(None, "abc", True), make("b", ["b1", "b2"], True)]
        picks = {0: ["b"], 1: ["b"], 2: ["a"], 3: ["b"], 4: ["a2"], 5: ["a", "c"], 6: ["a", "c"], 7: ["a", "c"],
                 8: ["b1", "b2"]}
        self.assertEqual(opt.compose(groups, picks, ""), "1b\nL1 b\n#3 a\nb\na2\n2 a, c\nL2 a, c\na, c\nb1, b2")

    def test_order_free_text_and_empty(self) -> None:
        groups = [make("1", "ab"), make("2", "ab"), make("3", "ab")]
        self.assertEqual(opt.compose(groups, {2: ["a"], 0: ["b"]}, "  because  "), "1b\n3a\n\nbecause")
        self.assertEqual(opt.compose(groups, {}, " only text "), "only text")
        self.assertEqual(opt.compose(groups, {}, ""), "")
        self.assertEqual(opt.compose(groups, {1: []}, "  "), "")

    def test_letters_as_written(self) -> None:
        self.assertEqual(opt.compose([make(None, "AB")], {0: ["B"]}, ""), "B")


class ReadBackTests(unittest.TestCase):
    def test_round_trip_of_every_line_form(self) -> None:
        groups = [make("1", "abc"), make("L1", "abc"), make("#3", "abc"), make(None, "abc"), make("a", ["a1", "a2"]),
                  make("2", "abc", True), make("L2", "abc", True), make(None, "abc", True)]
        for picks in ({0: ("b",), 1: ("c",)}, {2: ("a",), 4: ("a2",), 5: ("a", "c"), 6: ("a", "b", "c")}, {3: ("b",)},
                      {7: ("a", "c")}):
            for free in ("", "some words\n\nand more"):
                answer = opt.compose(groups, picks, free)
                back = opt.read_back(groups, answer)
                self.assertEqual((back.picks, back.free_text), (picks, free), answer)

    def test_forgiving_spelling(self) -> None:
        groups = [make("1", "abc"), make("2", "abc", True), make("L1", "abc")]
        back = opt.read_back(groups, "1 B\r\n2 a,c\r\nl1 a\r\n\r\nrest")
        self.assertEqual((back.picks, back.free_text), ({0: ("b",), 1: ("a", "c"), 2: ("a",)}, "rest"))
        self.assertEqual(opt.read_back(groups, "1b").picks, {0: ("b",)})

    def test_one_line_that_does_not_fit_makes_everything_free_text(self) -> None:
        groups = [make("1", "ab"), make("2", "ab")]
        for answer in ("1a\nhello", "1a\n1b", "1a\n2z", "1a\n3b", "hello\n\n1a", "1a, 1b", "1a\n2a, 2b"):
            back = opt.read_back(groups, answer)
            self.assertEqual((back.picks, back.free_text), ({}, answer), answer)
        self.assertEqual(opt.read_back(groups, ""), opt.ReadBack({}, ""))
        self.assertEqual(opt.read_back(groups, "  \n"), opt.ReadBack({}, ""))

    def test_a_radio_group_takes_one_letter_and_a_group_once(self) -> None:
        groups = [make("1", "abc")]
        self.assertEqual(opt.read_back(groups, "1 a, b").picks, {})
        self.assertEqual(opt.read_back(groups, "1a\n1b").picks, {})


class FingerprintTests(unittest.TestCase):
    def test_fingerprint_follows_keys_letters_and_multiple_flags(self) -> None:
        base = opt.fingerprint([make("1", "ab"), make("2", "ab")])
        self.assertEqual(base, opt.fingerprint([make("1", "ab"), make("2", "ab")]))
        for other in ([make("1", "ab"), make("3", "ab")], [make("1", "ab"), make("2", "abc")],
                      [make("1", "ab"), make("2", "ab", True)], [make("1", "ab")]):
            self.assertNotEqual(base, opt.fingerprint(other))
        group = opt.Group("1", "label", (opt.Option("a", "one", False), opt.Option("b", "two", True)), False)
        self.assertEqual(opt.fingerprint([group]), opt.fingerprint([make("1", "ab")]))  # texts are not part of it


if __name__ == "__main__":
    unittest.main()
