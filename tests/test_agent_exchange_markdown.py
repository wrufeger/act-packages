"""Tests of the Markdown of the exchange page: front matter, answer label, renderer. No server, no database."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "agent-exchange" / "post-template" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_exchange_markdown as md  # noqa: E402


class FrontMatterTests(unittest.TestCase):
    def test_front_matter_is_split_off(self) -> None:
        meta, body = md.split_front_matter("---\nid: Q12\ncreated: \"2026-12-13T10:20:30\"\nother: x\n---\nBody\n")
        self.assertEqual(meta, {"id": "Q12", "created": "2026-12-13T10:20:30", "other": "x"})
        self.assertEqual(body, "Body\n")

    def test_crlf_and_bom_front_matter(self) -> None:
        self.assertEqual(md.split_front_matter("---\r\nid: Q12\r\n---\r\nBody\r\n"), ({"id": "Q12"}, "Body\n"))
        self.assertEqual(md.split_front_matter("\ufeff---\nid: Q12\n---\nBody"), ({"id": "Q12"}, "Body"))
        self.assertEqual(md.split_front_matter("\ufeff---\r\nid: Q12\r\n---\r\nBody"), ({"id": "Q12"}, "Body"))
        self.assertEqual(md.split_front_matter("\ufeffplain"), ({}, "plain"))  # no block: the BOM is not shown
        self.assertEqual(md.entry_parts("\ufeff---\nid: Q7\n---\nText", "Q1")[0], "Q7")
        self.assertEqual(md.split_front_matter("\ufeff\ufeff---\nid: Q1\n---\nx"), ({}, "\ufeff---\nid: Q1\n---\nx"))

    def test_no_front_matter_without_exact_first_line(self) -> None:
        for text in ("Intro\n---\nid: Q1\n---\nx", " ---\nid: Q1\n---\nx", "--- \nid: Q1\n---\nx", ""):
            self.assertEqual(md.split_front_matter(text), ({}, text))

    def test_unclosed_or_late_closing_line_is_no_front_matter(self) -> None:
        unclosed = "---\nid: Q1\nBody"
        self.assertEqual(md.split_front_matter(unclosed), ({}, unclosed))
        within = "---\n" + "k: v\n" * 28 + "---\nrest"  # closing line is line 30
        self.assertEqual(md.split_front_matter(within)[1], "rest")
        late = "---\n" + "k: v\n" * 29 + "---\nrest"  # closing line is line 31
        self.assertEqual(md.split_front_matter(late), ({}, late))

    def test_entry_parts_badges(self) -> None:
        shown, created, html = md.entry_parts("---\nid: Q7\ncreated: 2026-12-13T10:20:30+01:00\n---\nText", "Q1")
        self.assertEqual((shown, created, html), ("Q7", "2026-12-13 10:20", "<p>Text</p>"))
        shown, created, _ = md.entry_parts("---\ncreated: yesterday\n---\nText", "Q1")
        self.assertEqual((shown, created), ("Q1", "yesterday"))  # id from the reported id, date as given
        self.assertEqual(md.entry_parts("Text", "U3")[:2], ("U3", None))
        self.assertEqual(md.entry_parts("---\nid: Q1\nBody", "U3")[0], "U3")  # unclosed: not front matter
        self.assertEqual(md.format_created("2026-12-13"), "2026-12-13 00:00")


class AnswerLabelTests(unittest.TestCase):
    def test_last_label_and_everything_after_is_cut(self) -> None:
        text = "Question?\n\n**Answer:**\n\nold\n**Antwort (A/B):** x\nmore"
        self.assertEqual(md.cut_answer_label(text), "Question?\n\n**Answer:**\n\nold")
        self.assertEqual(md.cut_answer_label("Q\n  **Answer:** short"), "Q")
        self.assertEqual(md.cut_answer_label("Q\n    **Answer:**"), "Q\n    **Answer:**")  # four spaces: code
        self.assertEqual(md.cut_answer_label("Question?\r\n\r\n**Answer:** x\r\nmore"), "Question?\n")  # CRLF input
        fenced = "Q\r\n```\r\n**Answer:**\r\n```\r\n"
        self.assertEqual(md.cut_answer_label(fenced), fenced)  # a label in a fence: nothing cut, text as given

    def test_label_inside_a_fence_is_not_cut(self) -> None:
        text = "Q\n```\n**Answer:**\nkept\n```\nafter"
        self.assertEqual(md.cut_answer_label(text), text)
        text = "Q\n~~~\n**Answer:**\n~~~\n**Answer:**\ngone"
        self.assertEqual(md.cut_answer_label(text), "Q\n~~~\n**Answer:**\n~~~")

    def test_label_forms_with_note_list_item_and_without_bold(self) -> None:
        for label in ("**Antwort (A/B):** x", "- **Antwort:**", "* **Answer:** x", "1. **Antwort:**", "Antwort: x",
                      "Answer:", "Antwort (A/B): x", "   Answer: x"):
            self.assertEqual(md.cut_answer_label(f"Q\n{label}\nmore"), "Q", label)
        for kept in ("    Answer: x", "Answers: x", "an Answer: x", "Answer x", "- **Answer** x", "```\nAnswer:\n```",
                     "  - Antwort:"):
            self.assertEqual(md.cut_answer_label(f"Q\n{kept}"), f"Q\n{kept}", kept)
        self.assertEqual(md.cut_answer_label("Q\nAntwort: a\nmore\n- **Antwort:** b\nlast"), "Q\nAntwort: a\nmore")  # last

    def test_a_label_without_bold_does_not_count_after_a_list_prefix(self) -> None:
        for kept in ("- Antwort: x", "* Answer: x", "1) Answer: x", "1. Antwort: x", "+ Antwort:"):
            self.assertEqual(md.cut_answer_label(f"Q\n{kept}\nmore"), f"Q\n{kept}\nmore", kept)
        for label in ("- **Antwort:**", "1) **Answer:** x"):  # bold keeps working in a list item
            self.assertEqual(md.cut_answer_label(f"Q\n{label}\nmore"), "Q", label)

    def test_other_bold_lines_stay(self) -> None:
        text = "**Answers:** no\n**Answer** without colon\ntext **Answer:** inside"
        self.assertEqual(md.cut_answer_label(text), text)


class RendererTests(unittest.TestCase):
    def test_headings_paragraphs_and_hr(self) -> None:
        self.assertEqual(md.render_markdown("# A\n## B ##\n### C\n#### D\n###### E\n####### no"),
                         "<h3>A</h3><h4>B</h4><h5>C</h5><h6>D</h6><h6>E</h6><p>####### no</p>")
        self.assertEqual(md.render_markdown("one\ntwo\n\nthree"), "<p>one two</p><p>three</p>")
        for rule in ("---", "***", "___", "- - -"):
            self.assertEqual(md.render_markdown(f"a\n{rule}\nb"), "<p>a</p><hr><p>b</p>")

    def test_inline_formatting(self) -> None:
        self.assertEqual(md.render_markdown("**b** __c__ *i* _j_ `x`"),
                         "<p><strong>b</strong> <strong>c</strong> <em>i</em> <em>j</em> <code>x</code></p>")
        self.assertEqual(md.render_markdown("snake_case_name and 2*3 and a * b"),
                         "<p>snake_case_name and 2*3 and a * b</p>")
        self.assertEqual(md.render_markdown("***both***"), "<p><em><strong>both</strong></em></p>")
        self.assertEqual(md.render_markdown("`` a`b ``"), "<p><code>a`b</code></p>")

    def test_inline_code_is_verbatim(self) -> None:
        self.assertEqual(md.render_markdown("`**x** <b>`"), "<p><code>**x** &lt;b&gt;</code></p>")

    def test_links_are_text_with_the_url_never_anchors(self) -> None:
        html = md.render_markdown("see [the *docs*](http://example.org/a?b=1&c=2) and [x](javascript:alert(1))")
        self.assertNotIn("<a ", html)
        self.assertIn("the <em>docs</em> (http://example.org/a?b=1&amp;c=2)", html)
        self.assertIn("x (javascript:alert(1)", html)
        self.assertEqual(md.render_markdown("[a](b c) [](u) []() [a]"), "<p>[a](b c) u []() [a]</p>")

    def test_lists_nested_ordered_and_continuation(self) -> None:
        html = md.render_markdown("- one\n  - nested a\n  - nested b\n- two\n  continues\n* other marker")
        self.assertEqual(html, "<ul><li>one<ul><li>nested a</li><li>nested b</li></ul></li>"
                               "<li>two continues</li><li>other marker</li></ul>")
        self.assertEqual(md.render_markdown("1. a\n2. b"), "<ol><li>a</li><li>b</li></ol>")
        self.assertEqual(md.render_markdown("5. a\n6. b"), '<ol start="5"><li>a</li><li>b</li></ol>')
        self.assertEqual(md.render_markdown("- a\n  1. x\n  2. y\n- b"),
                         "<ul><li>a<ol><li>x</li><li>y</li></ol></li><li>b</li></ul>")
        self.assertEqual(md.render_markdown("- a\n\n- b\n\ntext"), "<ul><li>a</li><li>b</li></ul><p>text</p>")
        self.assertEqual(md.render_markdown("- a\n+ b"), "<ul><li>a</li><li>b</li></ul>")

    def test_list_depth_is_capped(self) -> None:
        html = md.render_markdown("".join(" " * i + "- item\n" for i in range(40)))
        self.assertEqual(html.count("<ul>"), md.MAX_LIST_DEPTH)
        self.assertEqual(html.count("<li>"), 40)

    def test_blockquotes_nest_to_depth_five(self) -> None:
        self.assertEqual(md.render_markdown("> a\n> > b"), "<blockquote><p>a</p><blockquote><p>b</p></blockquote>"
                                                          "</blockquote>")
        html = md.render_markdown("> > > > > > deep")
        self.assertEqual(html.count("<blockquote>"), 5)
        self.assertIn("&gt; deep", html)  # deeper levels are shown as text

    def test_fenced_code_is_verbatim_and_escaped(self) -> None:
        html = md.render_markdown("```python\n**x** <b>y</b>\n# not a heading\n```\nafter")
        self.assertEqual(html, "<pre><code>**x** &lt;b&gt;y&lt;/b&gt;\n# not a heading</code></pre><p>after</p>")
        self.assertEqual(md.render_markdown("~~~\n```\n~~~"), "<pre><code>```</code></pre>")
        self.assertEqual(md.render_markdown("````\n```\ninner\n```\n````"), "<pre><code>```\ninner\n```</code></pre>")
        self.assertEqual(md.render_markdown("```\nunclosed <i>"), "<pre><code>unclosed &lt;i&gt;</code></pre>")

    def test_table_lines_become_a_pre_block(self) -> None:
        self.assertEqual(md.render_markdown("| a | b |\n|---|---|\n| <1> | 2 |\ntext"),
                         "<pre>| a | b |\n|---|---|\n| &lt;1&gt; | 2 |</pre><p>text</p>")

    def test_raw_html_is_shown_as_text(self) -> None:
        evil = '<script>alert("x")</script> & <img src=x onerror=y>'
        for text in (evil, f"# {evil}", f"- {evil}", f"> {evil}", f"**{evil}**", f"[{evil}]({evil})"):
            html = md.render_markdown(text)
            self.assertNotIn("<script", html)
            self.assertNotIn("<img", html)
            self.assertNotIn("<a ", html)
            self.assertIn("&lt;script&gt;", html)

    def test_pathological_input_finishes_with_bounded_output(self) -> None:
        for piece in ("*", "_", "[", "`", ">", "*a ", "_a ", "[a](", "`a", "> ", "- a\n", "[a](b c) ", "](",
                      "*a**b_c__ ", "  - x\n", "# ", "|", "```\n"):
            text = (piece * (50000 // len(piece) + 1))[:50000]
            html = md.render_markdown(text)
            self.assertLess(len(html), 1_000_000, piece)
            self.assertNotIn("<script", html)
        self.assertEqual(md.render_markdown("*" * 50000), "<hr>")
        self.assertEqual(md.render_markdown("[" * 50000), "<p>" + "[" * 50000 + "</p>")
        self.assertEqual(md.render_markdown("`" * 50000), "<pre><code></code></pre>")  # one unclosed fence
        self.assertEqual(md.render_markdown("a" + "`" * 49999), "<p>a" + "`" * 49999 + "</p>")
        self.assertEqual(md.render_markdown(">" * 50000).count("<blockquote>"), 5)
        self.assertEqual(md.render_markdown("a" + "*" * 49999), "<p>a" + "*" * 49999 + "</p>")

    def test_emphasis_depth_is_capped(self) -> None:
        text = "*a **b *c **d *e **f** e* d** c* b** a*"
        html = md.render_markdown(text)
        self.assertEqual(html.count("<em>") + html.count("<strong>"), md.MAX_EMPHASIS_DEPTH)

    def test_crlf_and_tabs(self) -> None:
        self.assertEqual(md.render_markdown("a\r\nb\r\n\r\n- x\r\n\t- y"),
                         "<p>a b</p><ul><li>x<ul><li>y</li></ul></li></ul>")


if __name__ == "__main__":
    unittest.main()
