"""Tests for audit_skills' count-drift core: pure values, no mocks, no live tree.

Run:  python3 -m unittest test_audit_skills   (from the scripts/ directory)
"""
import json
import os
import subprocess
import tempfile
import unittest

from audit_skills import (count_drift, collect_subcounts, subcount_conflicts,
                          PROVENANCE_RE, em_dash_lines, git_ignored)
import dashboard


def drift(text, skills=41, agents=8, rel="DOC.md"):
    return count_drift(rel, text, skills, agents)


class CountDriftTest(unittest.TestCase):
    # --- the happy path: written totals match reality -> silence ---
    def test_consistent_skills_and_agents_pass(self):
        self.assertEqual(drift("The pack ships 41 skills and 8 agents."), [])

    def test_consistent_across_lines(self):
        self.assertEqual(drift("41 skills\nsome prose\n8 agents\n"), [])

    # --- stale totals are flagged with file:line + expected/found ---
    def test_stale_skill_count_flagged(self):
        errs = drift("Now featuring 40 skills.", rel="README.md")
        self.assertEqual(len(errs), 1)
        self.assertIn("README.md:1", errs[0])
        self.assertIn("40", errs[0])       # the wrong number that was written
        self.assertIn("41", errs[0])       # the real count it should be
        self.assertIn("skills", errs[0])

    def test_stale_agent_count_flagged(self):
        errs = drift("a panel of 7 agents", rel="INTEGRATION.md")
        self.assertEqual(len(errs), 1)
        self.assertIn("INTEGRATION.md:1", errs[0])
        self.assertIn("7", errs[0])
        self.assertIn("8", errs[0])
        self.assertIn("agents", errs[0])

    def test_reports_correct_line_number(self):
        errs = drift("intro\nmore\n\n38 skills here", rel="x.md")
        self.assertEqual(len(errs), 1)
        self.assertIn("x.md:4", errs[0])

    def test_two_mentions_one_line_both_checked(self):
        errs = drift("we have 40 skills and 9 agents")
        self.assertEqual(len(errs), 2)

    # --- "subagents" / Portuguese "agentes" are agent-count claims too ---
    def test_subagents_noun_maps_to_agents(self):
        self.assertEqual(drift("8 subagents ship in .agents/"), [])
        self.assertEqual(len(drift("9 subagents ship in .agents/")), 1)

    def test_portuguese_agentes_checked(self):
        self.assertEqual(drift("Os 41 skills e 8 agentes."), [])
        self.assertEqual(len(drift("Os 41 skills e 9 agentes.")), 1)

    # --- breakdown sub-counts are NOT the total and must be ignored ---
    def test_breakdown_de_processo_not_flagged(self):
        self.assertEqual(drift("### As 20 skills de processo, agrupadas por fase"), [])

    def test_breakdown_de_dominio_not_flagged(self):
        self.assertEqual(drift("### As 18 skills de domínio (craft cross-cutting)"), [])

    def test_breakdown_skipped_but_total_on_same_line_still_checked(self):
        # the total is wrong; the trailing breakdown qualifier must not mask it
        errs = drift("**40 skills** | 20 skills de processo + 18 de domínio")
        self.assertEqual(len(errs), 1)
        self.assertIn("40", errs[0])


class SubCountConsistency(unittest.TestCase):
    """Sub-counts have no filesystem ground truth, so they're checked against
    each other: every doc must state the same per-category number."""

    @staticmethod
    def conflicts(*docs):
        seen: dict = {}
        for rel, body in docs:
            collect_subcounts(rel, body, seen)
        return subcount_conflicts(seen)

    def test_disagreeing_process_counts_are_flagged(self):
        # the exact regression a 41→42 pass left behind: one doc never updated
        errs = self.conflicts(("README.md", "21 *process* + 18 *domain* + 3 *meta*"),
                              ("MANUAL-PT-BR.md", "### As 20 skills de processo"))
        self.assertEqual(len(errs), 1)
        self.assertIn("process", errs[0])

    def test_agreeing_counts_pass(self):
        self.assertEqual(
            self.conflicts(("README.md", "21 *process* + 18 *domain* + 3 *meta*"),
                           ("MANUAL-PT-BR.md", "As 21 skills de processo e 18 de domínio")), [])

    def test_parenthetical_heading_counts_are_collected(self):
        # README states its sub-counts twice, in two shapes: the prose
        # "21 *process* + 18 *domain*" AND the section heading
        # "<b>Process skills (21)</b>". Only the digit-first shape was matched, so
        # a stale "(20)" heading sat next to a correct "21" and audited clean.
        errs = self.conflicts(("README.md", "<summary><b>Process skills (20)</b></summary>"),
                              ("README.md", "21 *process* + 18 *domain* + 3 *meta*"))
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("process", errs[0])

    def test_agreeing_parenthetical_heading_passes(self):
        self.assertEqual(
            self.conflicts(("README.md", "<summary><b>Process skills (21)</b></summary>"),
                           ("README.md", "<summary><b>Domain skills (18)</b></summary>"),
                           ("README.md", "21 *process* + 18 *domain* + 3 *meta*")), [])

    def test_provenance_row_is_not_a_pack_subcount(self):
        # "12 domain skills came from <upstream>" counts one source's contribution,
        # not what the pack holds: an external link marks it as provenance
        self.assertEqual(
            self.conflicts(("README.md", "| [x](https://github.com/x) | 12 domain skills | MIT |"),
                           ("README.md", "21 *process* + 18 *domain* + 3 *meta*")), [])


class ProvenanceInLoadedFiles(unittest.TestCase):
    """Skills/agents/commands carry only what they DO; credit lives in the docs."""

    def test_attribution_footer_is_caught(self):
        for line in ("> Adapted from `obra/superpowers` (`x`), MIT.",
                     "> Consolidated from `a/b` and `c/d`.",
                     "the pattern from github.com/foo/bar",
                     "see https://github.com/foo/bar",
                     "reinforced by `x/y` (MIT)"):
            self.assertTrue(PROVENANCE_RE.search(line), f"missed: {line}")

    def test_functional_content_is_not_flagged(self):
        for line in ('<svg xmlns="http://www.w3.org/2000/svg">',
                     "reach for [`impact-analysis`](../impact-analysis/SKILL.md) first",
                     "keep within-group spacing at half the between-group spacing"):
            self.assertIsNone(PROVENANCE_RE.search(line), f"false positive: {line}")


class EmDashTest(unittest.TestCase):
    def test_clean_text_passes(self):
        self.assertEqual(em_dash_lines("A.md", "a: b, c; d (e) - f\n1\u20133"), [])

    def test_em_dash_is_flagged_with_its_line(self):
        errs = em_dash_lines("A.md", "fine\nnot \u2014 fine\n")
        self.assertEqual(len(errs), 1)
        self.assertIn("A.md:2", errs[0])

    def test_escaped_form_in_code_is_allowed(self):
        self.assertEqual(em_dash_lines("x.py", 'RE = r"(?:\\u2014|:)"'), [])

    def test_html_entity_forms_are_flagged(self):
        """The HTML entity renders as an em dash: same rule as the character."""
        mdash, numeric = "&" + "mdash;", "&" + "#8212;"
        errs = em_dash_lines("page.html", f"<h2>Gates {mdash} last run</h2>\nok\n<p>a {numeric} b</p>")
        self.assertEqual(["page.html:1", "page.html:3"], [e.split(": ")[0] for e in errs])


class GitIgnoredTest(unittest.TestCase):
    """The audit judges the pack, not local artifacts git ignores (a stale dashboard)."""

    def test_lists_ignored_files_only(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "init", "-q", root], check=True)
            for name, text in ((".gitignore", "out.html\n"), ("out.html", "x"), ("a.md", "y")):
                with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                    f.write(text)
            self.assertEqual({"out.html"}, git_ignored(root))

    def test_outside_git_nothing_is_skipped(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(set(), git_ignored(root))


class WalkScopeTest(unittest.TestCase):
    """Scratch folders are skipped by their place in the repo, not by a word in
    the absolute path: a clone under /workspaces/ is still audited."""

    def setUp(self):
        import audit_skills
        self.audit = audit_skills
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "workspaces", "devmode")
        for rel, text in (("README.md", "[x](missing.md)\n"),
                          ("workspaces/exp/README.md", "[x](gone.md)\n"),
                          (".claude/worktrees/wt/README.md", "[x](gone.md)\n")):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        self.real, self.audit.ROOT = self.audit.ROOT, self.root

    def tearDown(self):
        self.audit.ROOT = self.real
        self.tmp.cleanup()

    def test_links_are_checked_under_a_workspaces_parent_and_scratch_is_skipped(self):
        self.assertEqual(["README.md -> missing.md (broken)"], self.audit.audit_links())


class DashboardNoEmDashTest(unittest.TestCase):
    def test_rendered_page_carries_no_em_dash(self):
        scores = {c: {"score": 8, "note": "n"} for c in dashboard.CRITERIA}
        history = [{"phase": "Align", "summary": "s", "scores": scores},
                   {"phase": "Review", "summary": "s", "scores": scores}]  # flat trend
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as empty:
            os.makedirs(os.path.join(root, ".devmode"))
            with open(os.path.join(root, ".devmode", "scorecard.json"), "w", encoding="utf-8") as f:
                json.dump(history, f)
            for page in (dashboard.render(root), dashboard.render(empty)):
                self.assertEqual([], em_dash_lines("devmode-dashboard.html", page))


if __name__ == "__main__":
    unittest.main()
