#!/usr/bin/env python3
"""Tests for the one reading of a skill's `description`.

audit_skills.py, build_skill_index.py and devmode_setup.py each read the
description of a SKILL.md, agent or command file. They must read it the same
way, so every case below runs through all three. Where the three disagreed,
the expected value is the strictest correct reading:

- a quoted value is unwrapped only when it is one well-formed quoted scalar
  (`''` and `\\"` are decoded); quotes inside a `>`/`|` block stay;
- a `>`/`|` block header is dropped with its chomping/indent indicator and
  any comment; `|` and `>-` inside the text stay;
- the frontmatter ends at a line that starts with `---`, not at the first
  `---` anywhere; with no closing line there is no frontmatter;
- runs of spaces inside a line are kept (the index row collapses them).

Run: python3 scripts/test_skill_frontmatter.py
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import audit_skills  # noqa: E402
import build_skill_index  # noqa: E402
import devmode_setup  # noqa: E402

CASES = {
    # name: (frontmatter file text, expected description)
    "plain": ("---\nname: x\ndescription: Plain words. Use when testing.\n---\nbody\n",
              "Plain words. Use when testing."),
    "double_quoted": ('---\nname: x\ndescription: "Interview first. Use when unclear."\n---\n',
                      "Interview first. Use when unclear."),
    "single_quoted": ("---\nname: x\ndescription: 'Interview first.'\n---\n", "Interview first."),
    "single_quoted_escape": ("---\nname: x\ndescription: 'It''s first.'\n---\n", "It's first."),
    "double_quoted_escape": ('---\nname: x\ndescription: "Say \\"hi\\" now"\n---\n', 'Say "hi" now'),
    "quoted_multiline": ('---\nname: x\ndescription: "First half,\n  second half."\n---\n',
                         "First half, second half."),
    "quote_only_at_start": ('---\nname: x\ndescription: "Foo" is the word\n---\n', '"Foo" is the word'),
    "folded_dash": ("---\nname: x\ndescription: >-\n  Test-first steps.\n  Use when coding.\n"
                    "disable-model-invocation: true\n---\n", "Test-first steps. Use when coding."),
    "folded_plain": ("---\nname: x\ndescription: >\n  Test-first steps.\n  Use when coding.\n---\n",
                     "Test-first steps. Use when coding."),
    "literal": ("---\nname: x\ndescription: |\n  Line one.\n  Line two.\n---\n", "Line one. Line two."),
    "literal_dash": ("---\nname: x\ndescription: |-\n  Line one.\n  Line two.\n---\n",
                     "Line one. Line two."),
    "folded_keep": ("---\nname: x\ndescription: >+\n  Kept.\n---\n", "Kept."),
    "folded_indent_indicator": ("---\nname: x\ndescription: >2-\n  Indented.\n---\n", "Indented."),
    "block_header_comment": ("---\nname: x\ndescription: >- # a note\n  Real text.\n---\n", "Real text."),
    "quotes_inside_block": ('---\nname: x\ndescription: >-\n  "Quoted in a block"\n---\n',
                            '"Quoted in a block"'),
    "multiline_plain": ("---\nname: x\ndescription: First line\n  continues here\n  and here.\n---\n",
                        "First line continues here and here."),
    "blank_line_in_block": ("---\nname: x\ndescription: |\n  One.\n\n  Two.\n---\n", "One. Two."),
    "colons_inside": ("---\nname: x\ndescription: Use when: the spec says a: b.\n---\n",
                      "Use when: the spec says a: b."),
    "key_like_continuation": ("---\nname: x\ndescription: >-\n  Note: indented key-like text.\n"
                              "  Use when X.\n---\n", "Note: indented key-like text. Use when X."),
    "pipe_and_fold_marks_inside": ("---\nname: x\ndescription: Read a | b and c >- d.\n---\n",
                                   "Read a | b and c >- d."),
    "dashes_inside": ("---\nname: x\ndescription: Before --- after. Use when.\n---\n",
                      "Before --- after. Use when."),
    "description_not_first": ("---\ndescription: Comes first.\nname: x\n---\n", "Comes first."),
    "missing": ("---\nname: x\n---\nbody\n", ""),
    "empty_value": ("---\nname: x\ndescription:\nother: y\n---\n", ""),
    "empty_quoted": ('---\nname: x\ndescription: ""\n---\n', ""),
    "empty_block": ("---\nname: x\ndescription: >-\nother: y\n---\n", ""),
    "no_frontmatter": ("# just a heading\ndescription: nope\n", ""),
    "unclosed": ("---\nname: x\ndescription: Never closed.\n", ""),
    "closing_line_without_newline": ("---\nname: x\ndescription: Last key\n---", "Last key"),
    "space_runs_kept": ("---\nname: x\ndescription:    Many    spaces   here.   \n---\n",
                        "Many    spaces   here."),
    "duplicate_key_last_wins": ("---\nname: x\ndescription: first\ndescription: second\n---\n", "second"),
}


def write(directory, name, text):
    path = os.path.join(directory, name + ".md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class OneDescriptionReadingTest(unittest.TestCase):
    """Every consumer reads the same description from the same file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def lanes(self, name, text):
        path = write(self.dir, name, text)
        return {
            "audit": lambda: audit_skills.description(text),
            "setup": lambda: devmode_setup.frontmatter(path)[1],
            # The index row is one line with space runs collapsed.
            "index": lambda: build_skill_index.description(path),
        }

    def test_every_consumer_reads_the_strictest_correct_description(self):
        for name, (text, expected) in CASES.items():
            for lane, read in self.lanes(name, text).items():
                want = " ".join(expected.split()) if lane == "index" else expected
                with self.subTest(case=name, lane=lane):
                    self.assertEqual(want, read())

    def test_frontmatter_dict_for_other_keys_is_unchanged(self):
        fm = audit_skills.frontmatter(CASES["folded_dash"][0])
        self.assertEqual("x", fm["name"])
        self.assertEqual("true", fm["disable-model-invocation"])
        self.assertIsNone(audit_skills.frontmatter(CASES["no_frontmatter"][0]))
        self.assertIsNone(audit_skills.frontmatter(CASES["unclosed"][0]))

    def test_setup_reads_the_hidden_flag_from_the_frontmatter_only(self):
        hidden = write(self.dir, "hidden", CASES["folded_dash"][0])
        listed = write(self.dir, "listed", "---\nname: x\ndescription: a --- b\n---\n"
                                           "disable-model-invocation: true\n")
        self.assertTrue(devmode_setup.frontmatter(hidden)[0]["hidden"])
        self.assertFalse(devmode_setup.frontmatter(listed)[0]["hidden"])
        self.assertEqual(({}, ""), devmode_setup.frontmatter(os.path.join(self.dir, "nope.md")))

    def test_the_consumers_hold_no_parser_of_their_own(self):
        for script in ("audit_skills.py", "build_skill_index.py", "devmode_setup.py"):
            with open(os.path.join(HERE, script), encoding="utf-8") as fh:
                source = fh.read()
            with self.subTest(script=script):
                self.assertIn("skill_frontmatter", source)
                self.assertNotIn("^description:", source)
                self.assertNotIn('split("---"', source)
                self.assertNotIn("def frontmatter(text", source)



class HiddenFlagTest(unittest.TestCase):
    """audit_skills and devmode_setup read `disable-model-invocation` the same way."""

    def test_the_audit_and_setup_agree_on_the_hidden_flag(self):
        import skill_frontmatter
        cases = {"true": True, "True": True, "TRUE": True, '"true"': True,
                 "false": False, "yes": False, "": False}
        for raw, want in cases.items():
            text = f"---\nname: x\ndisable-model-invocation: {raw}\ndescription: d\n---\n"
            self.assertEqual(skill_frontmatter.hidden(skill_frontmatter.parse(text)), want, raw)
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "SKILL.md")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.assertEqual(devmode_setup.frontmatter(path)[0]["hidden"], want, raw)
        missing = skill_frontmatter.parse("---\nname: x\ndescription: d\n---\n")
        self.assertFalse(skill_frontmatter.hidden(missing))
        self.assertFalse(skill_frontmatter.hidden(None))

if __name__ == "__main__":
    unittest.main()
