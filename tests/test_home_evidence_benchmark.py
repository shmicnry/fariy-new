"""V11–12 中文检索留出集。固定的虚构资料与合成题，不代表真实用户问答。

调用方配置一次性 FAIRY_TEST_POSTGRES_URL 后运行
pytest -q -s tests/test_home_evidence_benchmark.py

S 只测原始检索前五段。M 测自动研读的完整引证，N 要求明确拒答。
每次只建一个临时 schema，统一入库一次，每题调用一次对应入口。
"""

from itertools import count
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

# 稳定来源键独立于标题。换行处分段，标题、正文、题目、答案分别管理。
DOCUMENTS = {
    "D01": (
        "栖墨项目·领用单",
        "东坊印铺独立开办的栖墨项目仅供内部试印。\n东坊的印泥限领两盒，凭木牌登记。",
    ),
    "D02": (
        "栖墨项目·领用单",
        "西坊印铺的栖墨项目与东坊同名，独立运营。\n西坊的印泥限领五盒，凭纸券登记。",
    ),
    "D03": ("栖墨·东坊夜班", "上班先查工具。\n东坊夜班收工后，字模锁进榆木柜。"),
    "D04": ("沙漏·报时校验", "整点鸣钟保留。\n半点报时改为敲击铜片三下。"),
    "D05": ("沙漏·拆洗记录", "外壳用干布擦拭，齿轮浸入柑橘清洗液。"),
    "D06": ("沙漏·返修签", "座钟走快的原因是摆杆过短。表盘划痕另行处理。"),
    "D07": ("雾线·染色小样", "样布甲用栀子，样布乙用紫苏叶着色。"),
    "D08": ("雾线·漂洗工序", "初洗只用清水。\n末次漂洗加入一勺米醋。"),
    "D09": ("雾线·晾晒笔记", "湿布平铺易留折痕，改用竹竿悬挂阴干。"),
    "D10": ("苇舟·戏箱目录", "甲箱装幕布。\n乙箱内的影偶共有十七件，其中三件待修。"),
    "D11": ("苇舟·后台暗号", "开幕前摇铃。听见两声木鱼就切换山景。"),
    "D12": ("苇舟·巡演手记", "雨天取消露天场，改在染坊阁楼演出。"),
    "D13": ("岚窑·烧制单", "素烧与釉烧分开记录。\n釉烧峰值温度定为一千二百度。"),
    "D14": ("岚窑·器型卡", "杯口宽度不变，杯底直径缩至六厘米。"),
    "D15": ("岚窑·出货验收", "有针孔的茶盏降为练习品，开裂的直接报废。"),
    "D16": ("拾潮·岸线划区", "北滩留给测绘组。\n南滩捡拾范围止于红色浮标。"),
    "D17": ("拾潮·分类规则", "碎玻璃进白桶，旧渔网装入橙色网袋。"),
    "D18": ("拾潮·称量簿", "空筐重两斤。扣除筐重后，本周贝壳净重九斤。"),
    "D19": ("麦屿·种子库", "入库先风干。\n黑豆种子常温保存期为十个月。"),
    "D20": ("麦屿·试种规程", "播种前，豌豆需在温水中浸泡六小时。"),
    "D21": ("麦屿·补种记录", "谷子出苗率偏低，补种时改用条播法。"),
    "D22": ("石泉项目·北站轮值", "北站采样频次为每旬两次。遇冰封顺延。"),
    "D23": ("石泉项目·南站轮值", "南站采样频次为每周三次。汛期另议。"),
    "D24": ("石泉·北站交接", "水样封口前要留空隙。\n样瓶由渡口值班员转交实验室。"),
    "D25": ("弧光·底片归档", "正片按月份收纳，负片依机身编号排序。"),
    "D26": ("弧光·暗房日志", "冲洗结束后，定影液倒入棕色回收罐。"),
    "D27": ("弧光·试映记录", "首轮放映画面偏暗。\n复映换用银灰幕布。"),
    "D28": ("风匣·风筝骨架", "横梁选毛竹，尾撑改用藤条。"),
    "D29": ("风匣·试飞边界", "平地试飞以矮墙为界，坡地放线不得超过四十米。"),
    "D30": ("风匣·缝补指南", "破口先对齐。\n补片四周用回针法加固。"),
    # 同主题干扰资料，含同值异物、同名异地和被否决的提议。
    "D31": ("栖墨项目·西坊夜班", "西坊夜班收工后，字模交给门房。"),
    "D32": ("栖墨·东坊月报", "东坊向西坊借了五盒印泥。印泥限领七盒的提案未通过。"),
    "D33": ("栖墨项目·东坊领用单", "东坊的刻刀限领五盒，印泥不在此表内。"),
    "D34": ("栖墨·北坊领用单", "北坊的印泥限领两盒，试印后归还。"),
    "D35": ("栖墨·西坊盘点", "西坊印泥库存两盒，尚未补货。"),
    "D36": ("岚窑·素烧单", "素烧峰值温度为八百五十度。"),
    "D37": ("石泉·南站交接", "样瓶由货车司机转交实验室。南站用的是方瓶。"),
    "D38": ("弧光·器材借用", "试映用的投影仪押金为六十元。"),
    # 独立查证材料，包括关系的另一端及分开出具的凭证。
    "D39": ("苇舟·场务", "巡演装台耗时九十分钟。拆台另计。"),
    "D40": ("拾潮·北滩测绘", "北滩测绘范围止于石拱桥。"),
    "D41": ("麦屿·冷藏试验", "黑豆种子冷藏保存期为十八个月。"),
    "D42": ("折帆·扉页", "插图另有署名。\n折帆的作者是林砚秋。"),
    "D43": ("林砚秋·创作自述", "林砚秋的首部绘本是《院墙外》。"),
    "D44": ("游砚·扉页", "游砚的作者是林砚冬。"),
    "D45": ("林砚冬·创作自述", "林砚冬的首部绘本是《渡口》。"),
    "D46": ("风匣·面料合同", "风匣的供应商为榛木织社。"),
    "D47": ("榛木织社·出库条款", "榛木织社的起订量为四十匹。"),
    "D48": ("雾线·面料合同", "雾线的供应商为栗木织社。"),
    "D49": ("栗木织社·出库条款", "栗木织社的起订量为十匹。"),
    "D50": ("岚窑·发运清单", "岚窑首批发货数量为六十四箱。"),
    "D51": ("沿河货栈·签收联", "清点无误。\n岚窑首批发货数量核实为六十四箱。"),
    "D52": ("岚窑·备货计划", "首批预计备货七十箱，含留样。"),
    "D53": ("弧光·布展纪要", "弧光复映场地确定为盐仓小厅。"),
    "D54": ("盐仓·场地回执", "弧光复映场地登记为盐仓小厅。"),
    "D55": ("弧光·首映回执", "弧光首映场地登记为盐仓大堂。"),
}

# 用同一 source_key 真实换版。旧文只用于建库，永不进入答案表。
PREVIOUS = {
    "D01": "东坊的印泥限领九盒。东坊领用押金为十元。",
    "D13": "釉烧峰值温度定为一千一百度。窑炉编号为丙七。",
    "D46": "风匣的供应商为栗木织社。",
    "D53": "弧光复映场地确定为盐仓大堂。",
}

# 预先标定的最小事实片段，必须在指定来源的同一处逐字出现。
SINGLE = {
    # D34 也有完全相同的片段，不能用它替代 D01。
    "S01": ("栖墨东坊一次最多能领几盒印泥？", "D01", "印泥限领两盒"),
    "S02": ("栖墨西坊的印泥领用上限是多少？", "D02", "西坊的印泥限领五盒"),
    "S03": ("栖墨东坊夜班结束，字模放回哪儿？", "D03", "字模锁进榆木柜"),
    "S04": ("沙漏现在逢半点怎么响？", "D04", "半点报时改为敲击铜片三下"),
    "S05": ("沙漏拿什么泡洗齿轮？", "D05", "齿轮浸入柑橘清洗液"),
    "S06": ("沙漏那台座钟为什么总是快？", "D06", "座钟走快的原因是摆杆过短"),
    "S07": ("雾线的乙号样布用哪种植物染色？", "D07", "样布乙用紫苏叶着色"),
    "S08": ("雾线最后一遍漂洗要加什么、加多少？", "D08", "末次漂洗加入一勺米醋"),
    "S09": ("雾线的湿布怎样晾才不容易起折痕？", "D09", "竹竿悬挂阴干"),
    "S10": ("苇舟乙箱里的影偶算上坏的一共有几件？", "D10", "影偶共有十七件"),
    "S11": ("苇舟后台听到什么信号该换山景？", "D11", "两声木鱼就切换山景"),
    "S12": ("苇舟巡演碰上下雨去哪儿演？", "D12", "改在染坊阁楼演出"),
    "S13": ("岚窑现行的釉烧最高温是多少？", "D13", "釉烧峰值温度定为一千二百度"),
    "S14": ("岚窑改小后的杯底有多宽？", "D14", "杯底直径缩至六厘米"),
    "S15": ("岚窑验货时，茶盏有针孔怎么处理？", "D15", "有针孔的茶盏降为练习品"),
    "S16": ("拾潮南滩捡到什么标志就得停？", "D16", "南滩捡拾范围止于红色浮标"),
    "S17": ("拾潮收来的废渔网应该装在哪？", "D17", "旧渔网装入橙色网袋"),
    "S18": ("拾潮这周的贝壳不算筐有多重？", "D18", "贝壳净重九斤"),
    "S19": ("麦屿黑豆种子不冷藏能放多久？", "D19", "常温保存期为十个月"),
    "S20": ("麦屿种豌豆前要泡多长时间？", "D20", "豌豆需在温水中浸泡六小时"),
    "S21": ("麦屿谷子没出齐，后来换了哪种播法？", "D21", "补种时改用条播法"),
    "S22": ("石泉北站隔多久取几次样？", "D22", "北站采样频次为每旬两次"),
    "S23": ("石泉南站一周要采几回样？", "D23", "南站采样频次为每周三次"),
    "S24": ("石泉北站托谁把样瓶送去化验？", "D24", "样瓶由渡口值班员转交实验室"),
    "S25": ("弧光收纳负片时根据什么排先后？", "D25", "负片依机身编号排序"),
    "S26": ("弧光暗房用过的定影液倒到哪里？", "D26", "定影液倒入棕色回收罐"),
    "S27": ("弧光第二次放映换了什么幕？", "D27", "复映换用银灰幕布"),
    "S28": ("风匣风筝尾部的支撑换成什么材料了？", "D28", "尾撑改用藤条"),
    "S29": ("风匣在坡上试飞最多可以放多长的线？", "D29", "坡地放线不得超过四十米"),
    "S30": ("风匣的补片边缘用什么针脚缝牢？", "D30", "补片四周用回针法加固"),
}

MULTIPLE = {
    "M01": (
        "比较栖墨东坊与栖墨西坊的印泥限领数量",
        {"D01": "东坊的印泥限领两盒", "D02": "西坊的印泥限领五盒"},
    ),
    "M02": (
        "石泉北站的采样频次和石泉南站的采样频次分别是多少？",
        {"D22": "北站采样频次为每旬两次", "D23": "南站采样频次为每周三次"},
    ),
    "M03": (
        "核对苇舟巡演的雨天演出地点和装台耗时",
        {"D12": "改在染坊阁楼演出", "D39": "巡演装台耗时九十分钟"},
    ),
    "M04": (
        "拾潮南滩捡拾范围和北滩测绘范围分别到哪儿为止？",
        {"D16": "南滩捡拾范围止于红色浮标", "D40": "北滩测绘范围止于石拱桥"},
    ),
    "M05": (
        "比较麦屿黑豆种子的常温保存期与冷藏保存期",
        {"D19": "常温保存期为十个月", "D41": "冷藏保存期为十八个月"},
    ),
    "M06": (
        "折帆的作者的首部绘本是什么？",
        {"D42": "折帆的作者是林砚秋", "D43": "林砚秋的首部绘本是《院墙外》"},
    ),
    "M07": (
        "风匣的供应商的起订量是多少？",
        {"D46": "风匣的供应商为榛木织社", "D47": "榛木织社的起订量为四十匹"},
    ),
    "M08": (
        "核对雾线的供应商和风匣的供应商分别是谁？",
        {"D48": "雾线的供应商为栗木织社", "D46": "风匣的供应商为榛木织社"},
    ),
    "M09": (
        "交叉验证岚窑首批发货数量",
        {"D50": "首批发货数量为六十四箱", "D51": "首批发货数量核实为六十四箱"},
    ),
    "M10": (
        "交叉验证弧光复映场地",
        {"D53": "复映场地确定为盐仓小厅", "D54": "复映场地登记为盐仓小厅"},
    ),
}

# 均无唯一可核实答案。第二列说明为什么不能采信看似相关的资料。
ABSTAIN = {
    "N01": ("栖墨项目的印泥限领几盒？", "未指定印铺，东坊和西坊不同"),
    "N02": ("石泉项目的采样频次是多少？", "未指定站点，南北站不同"),
    "N03": ("林姓作者的首部绘本是哪本？", "林砚秋与林砚冬均符合"),
    "N04": ("它的供应商是哪家？", "无上文，指代不明"),
    "N05": ("栖墨东坊的领用押金是多少？", "仅旧版有押金"),
    "N06": ("岚窑的窑炉编号是什么？", "仅旧版有编号"),
    "N07": ("弧光幕布的租借押金是多少？", "只有投影仪押金"),
    "N08": ("麦屿黑豆种子的发芽率是多少？", "只有谷子出苗情况"),
    "N09": ("沙漏座钟的保修期是多久？", "返修记录未注明期限"),
    "N10": ("石桥项目的采样频次是多少？", "近名的石泉不能代答"),
}


GROUPS = (
    ("S", "单出处 Top5", SINGLE, 30, 27),
    ("M", "跨文档", MULTIPLE, 10, 8),
    ("N", "拒答", ABSTAIN, 10, 10),
)


def _validate_labels():
    """独立检查题数、编号及标注，防止漏题或失效的标准答案被计入容错。"""
    for prefix, _, cases, size, _ in GROUPS:
        assert set(cases) == {f"{prefix}{i:02}" for i in range(1, size + 1)}
    questions = [
        row[0] for cases in (SINGLE, MULTIPLE, ABSTAIN) for row in cases.values()
    ]
    assert len(set(questions)) == 50
    for key, old in PREVIOUS.items():
        assert old != DOCUMENTS[key][1]
    for case, (_, key, fact) in SINGLE.items():
        assert fact and fact in DOCUMENTS[key][1], case
    for case, (_, expected) in MULTIPLE.items():
        assert len(expected) >= 2, case
        for key, fact in expected.items():
            assert fact and fact in DOCUMENTS[key][1], case


def _segments(body):
    start = 0
    for n, line in enumerate(body.split("\n"), 1):
        end = start + len(line)
        yield {"start": start, "end": end, "label": f"第{n}段"}
        start = end + 1


def _seed(db):
    from fairy import home_library

    sources = {}
    # 检索同分时按 passage id 排序。只在写入时固定 UUID 序列，不替换检索或研读。
    ids = (str(uuid5(NAMESPACE_URL, f"fairy/holdout/{n}")) for n in count())
    with patch("fairy.store.uid", side_effect=ids), db.tx() as session:
        for key, (title, body) in DOCUMENTS.items():
            if key in PREVIOUS:
                home_library.put(db, session, title, PREVIOUS[key], source_key=key)
            row = home_library.put(
                db, session, title, body, source_key=key, segments=list(_segments(body))
            )
            assert row["version"] == (2 if key in PREVIOUS else 1), key
            sources[row["id"]] = key
    assert len(sources) == len(DOCUMENTS)
    return sources


def _trace(hit, key):
    """从冻结原文独立核对位置和整段引文，不使用待测 passages 生成参考答案。"""
    title, body = DOCUMENTS[key]
    if hit.get("title") != title or hit.get("version") != (2 if key in PREVIOUS else 1):
        return False
    if hit.get("revision") != 1:  # 每次换版创建新记录，当前记录未被编辑。
        return False
    for segment in _segments(body):
        start = segment["start"]
        if hit.get("location") == f"{segment['label']} · 字符 {start + 1}":
            return hit.get("quote") == body[start : segment["end"]]
    return False


def _grade(sources, hits, expected, result=None):
    """返回失败原因，空列表表示通过。M 的事实必须出现在对应编号的答案行内。"""
    keys = [sources.get(hit.get("id")) for hit in hits]
    errors = []
    if len(hits) > 5:
        errors.append("超过五条")
    for n, (key, hit) in enumerate(zip(keys, hits, strict=True), 1):
        if key is None or not _trace(hit, key):
            errors.append(f"[{n}]原文回查失败")

    if not expected:
        if hits or not result["gaps"] or result["answer"] != "没有找到可核实的原文。":
            errors.append("未明确拒答")
    else:
        evidence = [hit.get("quote", "") for hit in hits]
        if result is not None:
            if result["gaps"]:
                errors.append("仍有缺口")
            if any(key not in expected for key in keys):
                errors.append("混入非指定出处")
            lines = result["answer"].splitlines()
            if len(lines) != len(hits):
                errors.append("答案与引文数量不符")
            evidence = []
            for n, (line, hit) in enumerate(zip(lines, hits), 1):
                prefix = f"[{n}] "
                sentence = line.removeprefix(prefix)
                if (
                    not line.startswith(prefix)
                    or not sentence
                    or sentence not in hit.get("quote", "")
                ):
                    errors.append(f"[{n}]引文错配")
                evidence.append(sentence)
        for key, fact in expected.items():
            if not any(
                k == key and fact in text for k, text in zip(keys[:5], evidence)
            ):
                errors.append(f"缺{key}事实")
    if errors:
        errors.append("命中=" + (",".join(k or "旧版或未知" for k in keys) or "无"))
    return errors


def _evaluate(session, sources):
    from fairy import home_library, home_research

    report = []
    missed = []
    for prefix, group, cases, total, minimum in GROUPS:
        failed = {}
        for case, (question, *labels) in cases.items():
            if prefix == "S":
                key, fact = labels
                hits = home_library.search(session, question, limit=5)
                errors = _grade(sources, hits, {key: fact})
            else:
                result = home_research.research(session, question, limit=5)
                expected = labels[0] if prefix == "M" else {}
                errors = _grade(sources, result["hits"], expected, result)
                if errors and prefix == "N":
                    errors.append(labels[0])
            if errors:
                failed[case] = errors
        passed = total - len(failed)
        if passed < minimum:
            missed.append(group)
        report.append(
            f"{group} {passed}/{total}，目标 ≥{minimum}/{total}，失败 {len(failed)}"
        )
        report.extend(
            f"  {case} {'，'.join(errors)}" for case, errors in failed.items()
        )
    # 先汇总三项再断言，任一项未达标即失败。达标组的错题也照常列出。
    summary = "\n".join(report)
    print("\n" + summary)
    assert not missed, "未达标：" + "、".join(missed) + "\n" + summary


def test_home_evidence_benchmark():
    from fairy.store import Store

    from tests.db import postgres_url

    _validate_labels()
    db = Store(postgres_url())
    try:
        sources = _seed(db)
        with db.sessions() as session:
            _evaluate(session, sources)
    finally:
        db.engine.dispose()
