# prec-fp: why --affected-tests over-selects (PRELIMINARY, ablation numbers still coming)

Code under test: /home/user/wt/rev-prec. Line numbers: repo2graph/graphdiff.py.

## First causes (provenance trace, flask/httpx/starlette; false-selection counts, not yet "sole")

1. `note_test_importers` (3690-3719), called for EVERY walked node (run(), 3763-3765): every test file importing
   the file of any reached symbol is selected, whatever it uses from it. starlette: 7355 of 7709 false selections.
2. The same function forwards transitively (3715-3718, 3702-3710):
   - through any file with no def/class, even if it imports only under `if TYPE_CHECKING:` (starlette/types.py);
   - through any test helper, whatever the helper uses (tests/types.py imports starlette.types for annotations only
     and every test importing it is then selected: 2121 false selections for the one helper).
3. TESTS edges in `_WALKED_EDGE_TYPES` (754): flask 1140, httpx 866 first-hop false selections. Likely largely
   redundant with CALLS; to be ablated.
4. CALLS walk through `_uncalled_owner` (3481), `constructor_class`, INHERITS, `_value_users`; to be ablated.

Safe first change candidate (being measured): in note_test_importers do not forward through an importer whose
only import of the path is type-only (`if TYPE_CHECKING:` block, TS `import type`): nothing runs.
