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


def test_grid_video_loading_is_bounded_and_releases_previous_player():
    helpers = "\n".join(function_text(n) for n in (
        "releaseVideo", "releaseGridVideos", "playClipCard"))
    output = run_js("""
        const videos = Array.from({length:715}, () => ({
          src:'', pauses:0, loads:0,
          pause(){this.pauses++;}, removeAttribute(){this.src='';},
          load(){this.loads++;}, play(){return Promise.resolve();}
        }));
        const document = {querySelectorAll: () => videos.filter(v => v.src)};
    """ + helpers + """
        for (let i=0; i<715; i++) playClipCard(videos[i], '/clip/'+i);
        print(JSON.stringify({active:videos.filter(v=>v.src).length,
          firstReleased:videos[0].pauses, last:videos[714].src}));
        releaseGridVideos();
        print(videos.filter(v=>v.src).length);
    """)
    lines = output.strip().splitlines()
    assert json.loads(lines[0]) == {"active": 1, "firstReleased": 1, "last": "/clip/714"}
    assert lines[1] == "0"
    card = function_text("clipCard")
    assert '<video src=' not in card
    assert 'preload="none"' in card
    assert "releaseGridVideos();" in function_text("renderClips")


def test_rapid_arrow_skips_release_video_without_review_decisions():
    helpers = "\n".join(function_text(n) for n in (
        "releaseVideo", "renderReviewClip", "reviewGo"))
    output = run_js("""
        const state={kept:new Set(), unavailable:new Set(), denied:new Set()};
        const reviewClips=Array.from({length:20}, (_,i)=>({src:'/clip/'+i}));
        let reviewIdx=0, releases=0;
        const video={src:'old',pause(){},removeAttribute(){this.src='';releases++;},
          load(){},play(){return Promise.reject(new Error('interrupted'));}};
        const $ = id => id==='reviewVideo' ? video : {};
        function renderPlayerSelector(){} function updateReviewState(){}
        function exitReview(){releaseVideo(video);}
    """ + helpers + """
        for(let i=1;i<20;i++) reviewGo(i);
        print(JSON.stringify({src:video.src,releases,kept:state.kept.size,
          unavailable:state.unavailable.size,denied:state.denied.size}));
        reviewGo(20);
        print(video.src==='');
    """)
    lines = output.strip().splitlines()
    assert json.loads(lines[0]) == {"src": "/clip/19", "releases": 19,
                                  "kept": 0, "unavailable": 0, "denied": 0}
    assert lines[1] == "true"
    source = HTML.read_text()
    arrow = source.split('e.key === "ArrowRight"')[1].split('} else')[0]
    assert "reviewGo(reviewIdx + 1)" in arrow
    assert "state." not in arrow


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
