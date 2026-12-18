"""Offline V30 engine check. Supply a disposable node_modules with plyr and video.js, plus a silent MP4.
No external requests, user profile, account, player-specific selectors or production browser actions.
"""

import argparse
import base64
import json
import re
from pathlib import Path
import time

from playwright.sync_api import sync_playwright
from fastapi import HTTPException

from fairy.software_engine import solve

# Use accessible names computed by Chrome, not the library's CSS implementation.
ROLES = {
    "button": "button",
    "tab": "tab",
    "heading": "heading",
    "searchbox": "search",
    "StaticText": "text",
    "slider": "progress",
    "link": "link",
    "row": "row",
}


class Browser:
    def __init__(self, page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.send("Accessibility.enable")
        self.cdp.send("DOM.enable")
        self.cdp.send("DOM.getDocument")
        self.actions = []

    def observe(self):
        screen = []
        nodes = self.cdp.send("Accessibility.getFullAXTree")["nodes"]
        for item in nodes:
            role = ROLES.get(item.get("role", {}).get("value"))
            ref = item.get("backendDOMNodeId")
            if not role or not ref or item.get("ignored"):
                continue
            name = item.get("name", {}).get("value", "")
            if not name:
                continue
            props = {p["name"]: p["value"].get("value") for p in item.get("properties", [])}
            # Chrome's AX tree can omit aria-valuetext even when the slider supplies it.
            media_time = False
            if role == "progress":
                attrs = self.cdp.send("DOM.describeNode", {"backendNodeId": ref})["node"].get("attributes", [])
                description = dict(zip(attrs[::2], attrs[1::2])).get("aria-valuetext", "")
                stamp = r"(?:\d{1,3}:)?[0-5]?\d:[0-5]\d"
                media_time = bool(re.fullmatch(rf"{stamp}\s*(?:of|/)\s*{stamp}", description, re.I))
            if role in ("tab", "button", "search"):
                rid = self.cdp.send("DOM.resolveNode", {"backendNodeId": ref})["object"]["objectId"]
                visible = self.cdp.send(
                    "Runtime.callFunctionOn",
                    {
                        "objectId": rid,
                        "functionDeclaration": """function(){
                        const r=this.getBoundingClientRect();
                        const top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                        return this.checkVisibility({opacityProperty:true,visibilityProperty:true}) && this.contains(top);
                    }""",
                    },
                )["result"]["value"]
                if not visible:
                    continue
            screen.append(
                dict(
                    role=role,
                    name=name,
                    anchor=ref,
                    mediaTime=media_time,
                    selected=props.get("selected", False),
                    enabled=not props.get("disabled"),
                    value=item.get("value", {}).get("value", ""),
                )
            )
        return {"nodes": screen, "window": "fixture"}

    def perform(self, window, verb, target, query):
        assert window == "fixture" and verb == "press" and target in self.observe()["nodes"]
        role = target["role"]
        control = self.page.get_by_role(role, name=target["name"], exact=True)
        if control.count() > 1:
            raise HTTPException(409, "skill_ambiguous")
        control.click(timeout=3000)
        self.actions.append(role)


def exercise(context, root, clip, variant, route, index, stop=False):
    page = context.new_page()
    title = "样片 " + str(index)
    page.set_content(
        '<main style="width:500px"><h1></h1><video width="480" height="270" muted playsinline></video></main>'
    )
    page.locator("h1").evaluate("(e,s)=>e.textContent=s", title)
    page.locator("video").evaluate("(e,v)=>e.src=v", clip)
    page.wait_for_function("document.querySelector('video').readyState>=2")
    if variant == "plyr":
        page.add_style_tag(path=root / "plyr/dist/plyr.css")
        page.add_script_tag(path=root / "plyr/dist/plyr.min.js")
        page.evaluate(
            """() => {new Plyr('video',{loadSprite:false,hideControls:false,controls:['play','progress','current-time']})}"""
        )
    else:
        page.add_style_tag(path=root / "video.js/dist/video-js.min.css")
        page.add_script_tag(path=root / "video.js/dist/video.min.js")
        page.evaluate("""() => {const v=document.querySelector('video');v.className='video-js';
               videojs(v,{controls:true,inactivityTimeout:0})}""")
    if stop:
        page.evaluate("""() => {const v=document.querySelector('video');v.addEventListener('play',()=>v.pause());
            document.body.animate([{opacity:.85},{opacity:1}],{duration:100,iterations:Infinity})}""")
    page.wait_for_timeout(500)
    transport = Browser(page)
    start = time.monotonic()
    try:
        result = solve(transport, "play", title, lambda: None, route)
        observed = page.locator("video").evaluate("v=>[v.currentTime,v.paused]")
        assert not stop and result["proof"] == "playing" and observed[0] > 0 and not observed[1]
        print(variant, json.dumps(result), observed, round(time.monotonic() - start, 2), flush=True)
        return result["route"]
    except HTTPException as error:
        print(
            variant,
            error.detail,
            transport.actions,
            [(r["role"], r["name"]) for r in transport.observe()["nodes"]],
        )
        if not stop or error.detail != "skill_unverified":
            raise
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("modules", type=Path)
    parser.add_argument("movie", type=Path)
    parser.add_argument("--chrome", default="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    args = parser.parse_args()
    clip = "data:video/mp4;base64," + base64.b64encode(args.movie.read_bytes()).decode()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        context = browser.new_context(offline=True, service_workers="block")
        context.route("**/*", lambda r: r.abort())
        print(browser.version)
        route = ()
        for index, plugin in enumerate(("plyr", "plyr", "video.js", "plyr")):
            route = exercise(context, args.modules, clip, plugin, route, index, stop=index == 3)
        browser.close()


if __name__ == "__main__":
    main()
