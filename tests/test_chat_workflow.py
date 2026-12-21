"""Exercise the owner chat, approval, dispatch and receipt, substituting only native I/O."""
import pytest
from fairy import home_tasks, software_skills as skills, desktop_chat
from tests.test_desktop_learning import lab, software, allow, Surface
from tests.test_chat_todos import send
from tests.test_desktop_control import status
from tests.test_home_requests import inbox
from tests.test_routine_apps import permit

TEXT = "帮我在 Mac 上用 Sample Studio 和 Google Chrome 分别搜索星光"


@pytest.mark.parametrize("verb", ["搜索","核对","调整窗口复核并恢复"])
@pytest.mark.parametrize("final_match",[True,False])
def test_pair_from_chat_has_one_scope_and_two_verified_targets(lab, software, monkeypatch, final_match, verb):
    from fairy import desktop_workflow as flow
    service, c, _ = lab
    permit(c).raise_for_status()
    launched, active, actions = [], [], []
    class Partner(Surface):
        def __init__(self, pid, check):
            super().__init__()
            self.check, self.window = check, None
            self.base = dict(expectedPID=pid, bundle=str(pid), path="/sample")
        def exchange(self, action, **kw):
            from fastapi import HTTPException
            pid = self.base["expectedPID"]
            if action == "resume":
                assert active[-1] == kw["peer"]["pid"]
                active.append(pid)
            if active[-1] != pid:
                raise HTTPException(409, "focus_mismatch")
            if action == "resize":
                self.width = kw["width"]
            self.window = f"{pid}:7"
            actions.append(action)
            return dict(width=getattr(self, "width", 900), window=self.window, seal=dict(pid=pid, path="/sample", bundle=str(pid),
                        window=self.window, stamp="d"*64), matched=self.typed == kw.get("query") and (final_match or pid==501))
    def open_new(service, target, subject, check, epoch):
        active.append(501 + len(launched))
        launched.append(Partner(active[-1], check))
        if verb != "搜索":
            launched[-1].typed = "星光"
        return launched[-1]
    monkeypatch.setattr(flow, "open_new", open_new)
    monkeypatch.setattr(flow, "preflight", lambda *args: None)
    # Unfamiliar authorised bundles outnumber matching apps. Installation
    # order alone must never decide which ones receive a query.
    from uuid import uuid4
    import plistlib
    for _ in range(105):
        name = uuid4().hex[:12]
        path = software[2]/(name+".app")/"Contents"
        path.mkdir(parents=True)
        (path/"Info.plist").write_bytes(plistlib.dumps(dict(
            CFBundleIdentifier="org.example."+name, CFBundlePackageType="APPL")))
    auto = "在 Mac 上自己选两个应用分别"+verb+"晨光"
    with service.db.sessions() as session:
        assert len(skills.choices(session)) == 107
    assert "没有启动" in send(c, auto)["reply"]
    assert inbox(c)["pending_count"] == 0
    response = send(c, TEXT.replace("搜索", verb))
    assert all(k in response["reply"] for k in ["Sample Studio","Google Chrome","待确认"])
    assert not launched and inbox(c)["pending_count"] == 1
    allow(c)
    result = home_tasks.tick(service)
    if not final_match:
        assert result["status"] == "blocked"
        assert not c.get("/v2/home/software").json()["skills"]
        assert inbox(c)["pending_count"] == 0
        assert c.post("/v2/home/tasks/"+result["id"]+"/recheck",
                      json={"revision":result["revision"]}).status_code == 409
        assert not home_tasks.tick(service) and len(launched) == 2
        assert "没有启动" in send(c, auto)["reply"]
        assert inbox(c)["pending_count"] == 0
        return
    assert result["status"] == "completed", result
    plan=status(c)["plan"]
    assert plan["completed"] == len(plan["steps"]) == 4 and "星光" not in str(plan)
    assert active == [501,502,501,502]
    assert [a.typed for a in launched] == ["星光","星光"]
    assert actions.count("verify") == {"搜索":2, "核对":4, "调整窗口复核并恢复":8}[verb]
    assert len(c.get("/v2/home/software").json()["skills"]) == (2 if verb == "搜索" else 0)
    assert home_tasks.tick(service) is None
    if verb != "搜索":
        other = "核对" if verb != "核对" else "调整窗口复核并恢复"
        assert "没有启动" in send(c, auto.replace(verb,other))["reply"]
        with service.db.sessions() as session:
            prefs = flow.home.check_enabled(session)
            catalog = skills.identities(skills.choices(session))
            goal = "verify" if verb == "核对" else "layout"
            assert flow.recent_pair(session, prefs, catalog, goal) == ["Sample Studio", "Google Chrome"]
            replaced = {**catalog, "Google Chrome": ["changed"]}
            assert not flow.recent_pair(session, prefs, replaced, goal)
            with monkeypatch.context() as patch:
                patch.setattr(flow.resource_plan, "context", lambda *a: ["new"])
                assert not flow.recent_pair(session, prefs, catalog, goal)
            with monkeypatch.context() as patch:
                patch.setattr(home_tasks, "_receipt", lambda *a: None)
                assert not flow.recent_pair(session, prefs, catalog, goal)
            with monkeypatch.context() as patch:
                patch.setattr(skills, "learning", lambda *a: False)
                assert not flow.recent_pair(session, prefs, catalog, goal)
    proposal = send(c, auto)["reply"]
    assert all(label in proposal for label in ["Sample Studio", "Google Chrome", "晨光", "待确认"])
    assert "星光" not in proposal
    assert inbox(c)["pending_count"] == 1 and not home_tasks.tick(service)
    assert len(launched) == 2


def test_replaced_second_installation_prevents_first_launch(software,lab):
    _,_,root = software
    service,c,_ = lab
    assert "待确认" in send(c,TEXT)["reply"]
    allow(c)
    (root/"Google Chrome.app"/"change").touch()
    assert home_tasks.tick(service)["status"] == "blocked"


@pytest.mark.parametrize("text", [TEXT, "在Mac上分别用Sample Studio、Google Chrome核对「星光」",
                                  "请在Mac上先用Sample Studio搜索明月，再用Google Chrome查找晨光"])
def test_composes_from_untrusted_app_names_without_a_product_rule(text):
    command = desktop_chat.parse(text)
    assert command and len(command.targets) == 2


@pytest.mark.parametrize("suffix", ["，然后发送", "并删除记录", "并帮我购买", "验证码", "，打开网页"])
def test_no_partial_plan(suffix):
    assert not desktop_chat.parse(TEXT + suffix)


def test_unspecified_pair_proposes_installed_apps_without_granting_itself_access(lab):
    service, c, _ = lab
    permit(c).raise_for_status()
    result = send(c, "在 Mac 上自己选两个应用分别查找星光")["reply"]
    assert "待确认" in result and all(n in result for n in ["Sample Studio", "Google Chrome"])
    assert inbox(c)["pending_count"] == 1
    assert not home_tasks.tick(service)


def test_one_unproven_candidate_needs_consent_even_with_routine_permission(software, lab):
    service, c, _ = lab
    permit(c).raise_for_status()
    (software[2]/"Sample Studio.app"/"Contents"/"Info.plist").unlink()
    result = send(c, "在 Mac 上自己选应用查找星光")["reply"]
    assert "Google Chrome" in result and "待确认" in result
    assert inbox(c)["pending_count"] == 1
    assert not home_tasks.tick(service)


def test_unknown_and_private_targets_fail_as_a_whole(lab):
    service, c, _ = lab
    assert "没有启动" in send(c, TEXT.replace("Sample Studio", "Unknown App"))["reply"]
    assert not desktop_chat.parse(TEXT.replace("星光", "手机验证码"))
    assert inbox(c)["pending_count"] == 0 and not home_tasks.tick(service)


@pytest.mark.parametrize("verb,goal", [("核对","verify"),("调整窗口复核并恢复","layout")])
def test_auto_compare_is_not_a_search_or_an_implied_resize(verb, goal, lab):
    service, c, _ = lab
    request = "请在 Mac 上自己选两个应用分别"+verb+"Record 43128"
    parsed = desktop_chat.parse(request)
    assert parsed and parsed.targets == (("", goal, "Record 43128"),)*2
    assert "待确认" in send(c,request)["reply"]
    approval, = (i for i in inbox(c)["items"] if i["status"] == "pending")
    assert ("恢复宽度" in str(approval)) == (goal == "layout")
    assert not home_tasks.tick(service)


@pytest.mark.parametrize("miss", [False, True])
def test_temporary_layout_restores_original_after_visual_check(miss):
    from fairy.desktop_workflow import verify_layout
    from unittest.mock import Mock
    group = Mock()
    window = object()
    group.inspect.side_effect = [dict(width=850,height=540),dict(width=850,height=540)]
    group.verify.side_effect = [not miss,True]
    assert verify_layout(group,window,"subject") is (not miss)
    assert [op.args[1] for op in group.resize.call_args_list] == [802,850]


def test_no_resize_replay_after_interruption():
    from fairy.desktop_workflow import verify_layout
    from unittest.mock import Mock
    from fastapi import HTTPException
    group = Mock()
    group.inspect.return_value = dict(width=900,height=600)
    group.verify.side_effect = HTTPException(409,"desktop_interrupted")
    with pytest.raises(HTTPException):
        verify_layout(group,object(),"subject")
    assert group.resize.call_count == 1


def _declare(root, name, entries):
    import plistlib
    folder = root / (name + ".app") / "Contents"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Info.plist"
    contents = dict(CFBundleIdentifier="org.example." + name, CFBundlePackageType="APPL",
                    CFBundleDocumentTypes=entries)
    path.write_bytes(plistlib.dumps(contents))


def test_zero_history_joint_assignment_and_revision_fence(lab, software, monkeypatch):
    from fairy import document_roles
    monkeypatch.setattr(document_roles, "_system_extensions", lambda: {"public.html": {"html"}})
    from uuid import uuid4
    service, c, _ = lab
    root = software[2]
    ext = "x" + uuid4().hex[:5]
    first, second = ["Tool" + uuid4().hex[:8] for _ in range(2)]
    for _ in range(103):
        _declare(root, "Other" + uuid4().hex[:10], [dict(CFBundleTypeRole="Editor",CFBundleTypeExtensions=["*"])])
    editor = dict(CFBundleTypeRole="Editor", CFBundleTypeExtensions=[ext.upper()])
    viewer = dict(CFBundleTypeRole="Viewer", LSItemContentTypes=["public.html"])
    _declare(root, first, [viewer])
    _declare(root, second, [editor, viewer])
    text = f"请在 Mac 上自行选择 .html 查看器和 .{ext} 编辑器，分别核对 Record 32841"
    response = send(c, text)["reply"]
    assert all(k in response for k in (first, second, ext, "待确认")) and response.index(first) < response.index(second)
    assert inbox(c)["pending_count"] == 1 and not home_tasks.tick(service)
    detail = inbox(c)["items"][0]["detail"]
    assert f".html查看器 · {first}" in detail and f".{ext}编辑器 · {second}" in detail
    allow(c)
    _declare(root, second, [viewer])
    assert home_tasks.tick(service)["status"] == "blocked"


def test_equal_document_roles_do_not_guess_or_fallback_to_install_order(lab, software):
    _, c, _ = lab
    root = software[2]
    for name, role in (("North","Editor"),("West","Editor"),("East","Viewer")):
        _declare(root,name,[dict(CFBundleTypeRole=role, CFBundleTypeExtensions=["flow"])])
    q = "在Mac上自己选.flow查看器与.flow编辑器分别核对晨光"
    assert desktop_chat.parse(q)
    assert "没有启动" in send(c,q)["reply"]
    assert not inbox(c)["pending_count"]
    for bad in (q+"，然后删除", q.replace(".flow","../file"), q.replace("晨光","我的验证码")):
        assert not desktop_chat.parse(bad)


def test_scoped_navigation_is_rechecked_after_switch_without_replaying_controls():
    from fairy import desktop_workflow as flow
    from fastapi import HTTPException
    from unittest.mock import Mock
    assert desktop_chat.parse("在 Mac 上用 North 和 East 分别进入栏目晨光").targets[0][1] == "navigate"
    surface = Mock()
    surface.window = "567:3"
    node = dict(role="tab",name="晨光",selected=True)
    surface.observe.return_value = dict(window=surface.window,nodes=[node])
    flow.confirm_selection(surface, "晨光")
    for nodes in ([], [dict(node,selected=False)], [node,node], [node,dict(role="alert",name="")]):
        surface.observe.return_value = dict(window=surface.window,nodes=nodes)
        with pytest.raises(HTTPException):
            flow.confirm_selection(surface, "晨光")
    surface.perform.assert_not_called()


@pytest.mark.parametrize("change", [False, True])
def test_single_document_role_requires_one_time_consent_and_rechecks(change, lab, software):
    from uuid import uuid4
    service, c, surfaces = lab
    ext, name = "d"+uuid4().hex[:5], "Tool"+uuid4().hex[:8]
    decl = dict(CFBundleTypeRole="Editor", CFBundleTypeExtensions=[ext])
    _declare(software[2], name, [decl])
    request = f"在 Mac 上自行选择 .{ext.upper()} 编辑器查找晨光"
    assert name in send(c, request)["reply"]
    approval, = (i for i in inbox(c)["items"] if i["status"] == "pending")
    assert f".{ext}编辑器" in approval["detail"] and "不自动打开文件" in approval["detail"]
    assert not any(a["choice"]=="allow_always" for a in approval["actions"])
    assert not home_tasks.tick(service)
    allow(c)
    surface = Surface()
    surfaces.append(surface)
    if change:
        _declare(software[2], name, [dict(decl, LSHandlerRank="None")])
    result = home_tasks.tick(service)
    assert result["status"] == ("blocked" if change else "completed")
    assert (surface.typed == "晨光") == (not change)
    assert not desktop_chat.parse(request + "并删除文件")


@pytest.mark.parametrize("count,interrupt", [(2,False),(3,False),(4,False),(4,True)])
def test_mixed_roles_plan_runs_with_bound_windows_and_one_receipt(lab, software, monkeypatch, count, interrupt):
    from fairy import desktop_workflow as flow
    from uuid import uuid4
    service, c, _ = lab
    root = software[2]
    names = ["Desk"+uuid4().hex[:8] for _ in range(count)]
    formats = ["x"+uuid4().hex[:4]+chr(97+i) for i in range(count)]
    terms = ["晨光", "薄雾", "微风", "星光"]
    verbs = ["核对","调整窗口复核并恢复","查找","核对"]
    commands = []
    for i, name in enumerate(names):
        # Only one globally feasible match, even though the first role has many candidates.
        _declare(root, name, [dict(CFBundleTypeRole="Editor", CFBundleTypeExtensions=formats[:i+1])])
        commands.append(f"用 .{formats[i]} 编辑器{verbs[i]}{terms[i]}")
    active, issued, opened = [], [], []

    class Window(Surface):
        def __init__(self, pid, term, check):
            super().__init__()
            self.window, self.width, self.check = None, 900, check
            self.base = dict(expectedPID=pid,bundle=str(pid),path="/sample")
            if pid != 3:
                self.typed = term

        def exchange(self, action, **kw):
            from fastapi import HTTPException
            pid = self.base["expectedPID"]
            if action == "resume":
                assert kw["peer"]["pid"] == active[-1]
                active.append(pid)
            if pid != active[-1]:
                raise HTTPException(409, "focus_mismatch")
            if action == "resize":
                issued.append((pid,kw["width"]))
                self.width = kw["width"]
            self.window = f"{pid}:5"
            ok = self.typed == kw.get("query") and not (interrupt and len(active)>count and pid==1)
            return dict(window=self.window,width=self.width,matched=ok,
                        seal=dict(pid=pid,bundle=str(pid),path="/sample",window=self.window,stamp="c"*64))

    def launch(service, target, subject, check, epoch):
        assert target["name"] == names[len(opened)]
        active.append(len(opened)+1)
        opened.append(Window(active[-1],subject,check))
        return opened[-1]

    monkeypatch.setattr(flow,"preflight",lambda *a:None)
    monkeypatch.setattr(flow,"open_new",launch)
    query = "请在 Mac 上先" + "，再".join(commands)
    parsed = desktop_chat.parse(query)
    assert parsed and len(parsed.targets)==count
    reply = send(c, query)["reply"]
    assert all(name in reply for name in names)
    ticket, = (k for k in inbox(c)["items"] if k["status"]=="pending")
    assert all(name in ticket["detail"] for name in names)
    assert not home_tasks.tick(service) and not opened
    allow(c)
    result = home_tasks.tick(service)
    assert issued == [(2,852),(2,900)]
    assert not home_tasks.tick(service)
    plan = status(c)["plan"]
    assert len(plan["steps"]) == count*2 and all(term not in str(plan) for term in terms)
    if interrupt:
        assert result["status"] == "blocked" and not c.get("/v2/home/software").json()["skills"]
    else:
        assert result["status"]=="completed" and plan["completed"]==count*2
        assert active == list(range(1,count+1))*2
        if count >= 3:
            assert opened[2].typed == terms[2]


def test_plan_refuses_oversized_or_partial_action_lists():
    q = "在Mac上用A核对晨光，再用B查找薄雾，再用C核对星光，再用D核对夜色"
    assert len(desktop_chat.parse(q).targets)==4
    for suffix in ("，再用E查找低云","，然后删除全部","，再用D付款"):
        assert not desktop_chat.parse(q+suffix)


@pytest.mark.parametrize("text,targets",[
    ("请在 Mac 上用霜月和 .abc 编辑器分别核对「街角」、「水边」",
     (("霜月","verify","街角"),(".abc编辑器","verify","水边"))),
    ("在 Mac 上先用 .lm 查看器查找「早报」，再到晨钟里核对同一关键词，最后用风铃核对同一关键词",
     ((".lm查看器","find","早报"),("晨钟","verify","早报"),("风铃","verify","早报"))),
    ("在 Mac 上用 A、B 和 C 分别搜索「风」、「雨」和「云」，接着用 D 查找「同一关键词」",
     (("A","find","风"),("B","find","雨"),("C","find","云"),("D","find","同一关键词"))),
    ("在 Mac 上用 A 和 B 搜索「河流」，最后在 C 中查找相同的内容",
     (("A","find","河流"),("B","find","河流"),("C","find","河流"))),
])
def test_bind_explicit_owner_terms_to_targets(text,targets):
    plan = desktop_chat.parse(text)
    assert plan and plan.targets == targets


@pytest.mark.parametrize("rest",[
    "用 A 和 B 分别核对「春」、「夏」、「秋」",
    "用 A 和 B 分别搜索「山」和「水」和「云」",
    "用 A 和 B 分别搜索同一关键词",
    "用 A 和 B 分别搜索春和秋",
    "用 A 和 B 搜索「山」和「水」",
    "用 A 和 B 核对「春」、「夏」",
    "用 A 和 B 分别搜索「春」、「密码」",
    "用 A 和 B 核对同一关键词",
    "用 A 和 B 分别核对「春」、「夏」，再用 C 搜索同一关键词",
    "用 A 查找春，最后用 B 核对登录验证码",
    "用 A 和 B 分别核对「春」、「夏」然后删除",
    "用 A 和 B 核对「春」并发送",
])
def test_ambiguous_or_unsafe_terms_cannot_start_a_prefix(rest):
    assert not desktop_chat.parse("在 Mac 上"+rest)


def test_joint_named_and_implicit_assignment_is_pinned(lab,software):
    service,c,_ = lab
    root = software[2]
    viewer = dict(CFBundleTypeRole="Viewer", CFBundleTypeExtensions=["zeta"])
    editor = dict(CFBundleTypeRole="Editor", CFBundleTypeExtensions=["zeta"])
    _declare(root,"Rain",[viewer])
    _declare(root,"Snow",[viewer,editor])
    _declare(root,"Wind",[editor])
    query = "在Mac上先用Rain核对「春雨」，再用.zeta查看器核对同一关键词，最后用.zeta编辑器搜索「秋天」"
    reply = send(c,query)["reply"]
    assert "待确认" in reply and "Rain · 只读核对「春雨」" in reply
    ticket, = [i for i in inbox(c)["items"] if i["status"]=="pending"]
    assert ".zeta查看器 · Snow · 只读核对「春雨」" in ticket["detail"]
    assert ".zeta编辑器 · Wind · 搜索「秋天」" in ticket["detail"]
    assert all(a["choice"] != "allow_always" for a in ticket["actions"])
    assert not home_tasks.tick(service)
    allow(c)
    _declare(root,"Wind",[viewer])
    assert home_tasks.tick(service)["status"] == "blocked"


def test_ambiguous_mixed_assignment_cannot_disclose_term(lab,software):
    service,c,_ = lab
    for name in ("East","North","West"):
        _declare(software[2],name,[dict(CFBundleTypeRole="Editor", CFBundleTypeExtensions=["abc"])])
    query = "在Mac上用East和.abc编辑器分别搜索「山河」、「烟霞」"
    reply=send(c,query)["reply"]
    assert "没有启动" in reply and not inbox(c)["pending_count"]
    assert not home_tasks.tick(service)


def test_competing_role_uses_live_skill_only_as_a_proposal(lab,software):
    from tests.test_desktop_learning import practice
    service,c,surfaces = lab
    for name in ("North","South"):
        _declare(software[2],name,[dict(CFBundleTypeRole="Editor",CFBundleTypeExtensions=["lake"])])
    query = "在 Mac 上用 Sample Studio 核对早安，再用 .lake 编辑器搜索同一关键词"
    assert "没有启动" in send(c,query)["reply"]
    for term in ("春天","秋天"):
        practice(c,term,app="South")
        allow(c)
        surfaces.append(Surface())
        assert home_tasks.tick(service)["status"]=="completed"
    reply = send(c,query)["reply"]
    assert "待确认" in reply and ".lake编辑器 · South · 搜索「早安」" in reply
    assert "春天" not in reply and "秋天" not in reply
    assert not home_tasks.tick(service)
    allow(c,"reject")
    (software[2]/"South.app"/"change").touch()
    assert "没有启动" in send(c,query)["reply"]


def test_auto_group_respects_explicit_parallel_terms():
    result = desktop_chat.parse("在Mac上自行选择.a查看器、.b编辑器与.c编辑器，分别核对「山」、「海」、「风」")
    assert result and result.targets == ((".a查看器","verify","山"),(".b编辑器","verify","海"),(".c编辑器","verify","风"))
    assert not desktop_chat.parse("在Mac上自行选择.a查看器与.b编辑器，分别核对同一关键词")


@pytest.mark.parametrize("count", ["两个", "3款", "四个"])
def test_anonymous_group_pairs_literals_before_selecting_receivers(count):
    terms = ["山溪","湖泊","草原","海岸"][:{"两个":2,"3款":3,"四个":4}[count]]
    base = f"在 Mac 上自行选择{count}应用，分别搜索"
    command = desktop_chat.parse(base + "、".join("「"+term+"」" for term in terms))
    assert command and command.targets == tuple(("", "find", term) for term in terms)
    assert not desktop_chat.parse(base + "山溪和湖泊")
    assert not desktop_chat.parse(base + "、".join("「"+term+"」" for term in terms+["山谷"]))
    assert not desktop_chat.parse(base + "、".join("「"+term+"」" for term in [*terms[:-1],"密码"]))


def test_anonymous_group_shows_actual_mapping_before_consent(lab, software):
    service, c, _ = lab
    _declare(software[2],"Autumn",[dict(CFBundleTypeRole="Viewer",CFBundleTypeExtensions=["fog"])])
    query = "在Mac上自己选三款软件分别核对「山溪」与「湖泊」和「草原」"
    answer = send(c,query)["reply"]
    assert "待确认" in answer
    ticket, = [i for i in inbox(c)["items"] if i["status"]=="pending"]
    for text in (answer, ticket["detail"]):
        parts = text.split("→")
        assert len(parts) == 3
        assert all(name in text for name in ("Sample Studio","Google Chrome","Autumn"))
        assert all(f"核对「{term}」" in part for term,part in zip(("山溪","湖泊","草原"),parts))
    assert all(a["choice"] != "allow_always" for a in ticket["actions"])
    assert not home_tasks.tick(service)
