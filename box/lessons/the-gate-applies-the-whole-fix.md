# The gate applies the whole fix

**Rule:** Apply the fix from the repository's top level and confirm every hunk is in the tree before the green run; a step that reports success having done less is a harness error, never a verdict. Evidence row: [Gate must apply the whole fix before the green run (05)](../../EVIDENCE.md)

**Why:** `git apply` run from a subfolder skips files outside it and still exits 0, so the green run sees the buggy tree and the verdict blames a correct test.

**Incident:** With the command run in a package folder of a monorepo, the gate reported "still FAILS after the fix" for a fix it had never applied.

**Enforced by:** `tests/test_red_green_gate.py::test_fix_outside_dir_is_applied_from_the_top_level`; `tests/test_red_green_gate.py::test_gate_refuses_a_skipped_file_in_preflight`; `tests/test_red_green_gate.py::test_gate_refuses_an_apply_that_changed_nothing`

**Evidence:** observed

**Status:** enforced
