# Polder scene studies

These are scene-specific construction studies, not a complete scene or an installer.
Use only on a disposable copy of the matching `/obj/POLDER_LANDSCAPE` network.
`assets/polder/polder_sop.py` is embedded Python SOP source and requires Houdini's `hou`.
`pollard.py` and `polder_finish.py` create nodes and change wiring on the connected
scene; they are not idempotent and failures can leave partial edits. Inspect the
named inputs first. They do not save a HIP.

With the project installed and `HOUDINI_HOST` set to the test host on port 18811,
run `python examples/polder_scene/polder_review.py` to capture the existing main
and spring cameras at frame 16 in the current directory. Existing files are not overwritten.
