"""Execute UI geometry helpers with JavaScriptCore, without a browser dependency."""
import json
from pathlib import Path
import subprocess

import pytest

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
HTML = Path(__file__).resolve().parents[1] / "src/hoopclips/webapp/index.html"


def run_js(code):
    if not JSC.exists():
        pytest.skip("JavaScriptCore CLI is not installed")
    result = subprocess.run([str(JSC), "-e", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def function_text(name):
    source = HTML.read_text()
    start = source.index("function " + name + "(")
    # These helpers end at a column-zero brace; nested blocks are indented.
    end = source.index("\n}", start) + 2
    if source[max(0, start-6):start] == "async ":
        start -= 6
    return source[start:end]


def test_complete_ui_script_parses():
    script = HTML.read_text().split("<script>")[1].split("</script>")[0]
    assert "parsed" in run_js("new Function(" + json.dumps(script) + "); print('parsed');")


def test_editing_part_two_does_not_overwrite_part_one():
    helpers = "\n".join(function_text(n) for n in ("clampBox", "setRimBox", "setRimBoxAlt"))
    output = run_js("""
        const state = {rimBoxes:[{x:1}], rimBoxesAutoDetected:[], rimAltBoxes:[{x:2}], rimAltBoxesAutoDetected:[]};
        let labelerPartIndex = 1, rimBoxVid, rimBoxAltVid, rimBoxAutoDetected, rimBoxAltAutoDetected;
        const $ = () => ({videoWidth:1920, videoHeight:1080});
        function renderRimBox() {}
    """ + helpers + """
        setRimBox({x:100,y:200,w:120,h:60});
        setRimBoxAlt({x:1100,y:200,w:120,h:60});
        print(JSON.stringify(state));
    """)
    state = json.loads(output.strip().splitlines()[-1])
    assert state["rimBoxes"][0] == {"x": 1}
    assert state["rimAltBoxes"][0] == {"x": 2}
    assert state["rimBoxes"][1]["x"] == 100
    assert state["rimAltBoxes"][1]["x"] == 1100


def test_equal_resolution_files_are_each_calibrated():
    output = run_js("""
        let scans=0;
        const URL = {createObjectURL: () => 'local', revokeObjectURL: () => {}};
        const document = {createElement: () => ({
            videoWidth:1920, videoHeight:1080,
            addEventListener(name, cb) { if(name === 'loadeddata') this.ready = cb; },
            load() { if(this.ready) { const cb=this.ready; this.ready=null; cb(); } },
            removeAttribute() {}
        })};
        async function autoDetectRimBoxes() { scans++; return [{x:scans*100,y:10,w:80,h:40}]; }
    """ + function_text("rimBoxForFile") + """
        (async () => {
            const reference = {width:1920,height:1080,box:{x:1,y:2,w:3,h:4}};
            const first = await rimBoxForFile({name:'a'}, reference);
            const second = await rimBoxForFile({name:'b'}, reference);
            print(JSON.stringify({scans,first:first.box.x,second:second.box.x}));
        })();
    """)
    assert json.loads(output.strip().splitlines()[-1]) == {"scans": 2, "first": 100, "second": 200}


def test_review_filter_preserves_uncertain_candidates_in_all_view():
    output = run_js(function_text("filterShotReview") + """
        const clips = [{index:1,verification_status:'uncertain'}, {index:2,verification_status:'verified_make'}];
        print(JSON.stringify({all:filterShotReview(clips,'all').length,
          uncertain:filterShotReview(clips,'uncertain').map(c=>c.index),
          tracked:filterShotReview(clips,'verified_make').map(c=>c.index),
          original:clips.length}));
    """)
    assert json.loads(output.strip().splitlines()[-1]) == {
        "all": 2, "uncertain": [1], "tracked": [2], "original": 2,
    }


def test_ui_submits_explicit_denials_without_hidden_candidates():
    source = HTML.read_text()
    begin = source.index('$("confirmBtn").addEventListener("click"')
    handler = source[begin:source.index("// ---- assemble", begin)]
    output = run_js("""
        let submit, payload;
        const state = {kept:new Set(),denied:new Set(),unavailable:new Set(),
                       scorerOverride:new Map(),confirmedIndices:new Set()};
        const button = {addEventListener: (_, fn) => {submit=fn;}, disabled:true};
        const $ = () => button;
        const setStatus = () => {}, render = () => {};
        async function postJSON(path, body) { payload=body; return {}; }
        const card = {classList:{remove(){},add(){}}};
    """ + function_text("refreshConfirmBtn") + function_text("markClip") + handler + """
        (async () => {
            markClip(3, card, 'deny');
            const denyOnlyEnabled = !button.disabled;
            markClip(1, card, 'keep');
            // Clip 2 is hidden by the filter and never reviewed.
            await submit();
            print(JSON.stringify({payload,denyOnlyEnabled,pending:state.denied.size}));
        })();
    """)
    result = json.loads(output.strip().splitlines()[-1])
    assert result == {"payload": {"keep": "1", "unavailable": "", "deny": "3", "scorer_overrides": {}},
                      "denyOnlyEnabled": True, "pending": 0}
