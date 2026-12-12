"""Synthetic Chinese evidence retrieval benchmark. No personal files or model calls.

Top five passages must contain the answer-bearing text from every required source.
Empty results represent abstention here. This tests retrieval, not generated answers.
"""

import pytest
from fairy import home_library
from fairy.store import Store

from tests.db import postgres_url

# Project-specific source title, original note, question, required quotation.
SINGLE = [
    (
        "星港·立项会",
        "星港计划让夜班职工也能借书。试点负责人由陈雪担任。",
        "星港试点交给谁负责？",
        "陈雪",
    ),
    (
        "星港·开放安排",
        "流动书车最晚开放至二十二点半，周一例行保养。",
        "星港的流动书车晚上几点关门？",
        "二十二点半",
    ),
    (
        "星港·还书流程",
        "书车停运期间，请将归还的图书放入东门蓝色回收箱。",
        "星港书车停运期间去哪里还书？",
        "东门蓝色回收箱",
    ),
    (
        "青苔·样地手册",
        "屋顶花园设置了十二块试验样地，每块用石条隔开。",
        "青苔屋顶花园共划分几块样地？",
        "十二块",
    ),
    (
        "青苔·灌溉计划",
        "灌溉采用雨水桶供水。连续降雨时暂停自动供水。",
        "青苔项目用什么给花园供水？",
        "雨水桶",
    ),
    (
        "青苔·现场日志",
        "为避开午后高温，志愿者改在清晨六点测量土壤湿度。",
        "青苔的土壤湿度调整到什么时候测？",
        "清晨六点",
    ),
    (
        "云梯·课程说明",
        "入门课程采用纸板制作桥梁模型，搭建完成后展出。",
        "云梯课上的桥梁模型用什么材料做？",
        "纸板",
    ),
    (
        "云梯·报名通知",
        "每组最多接收八名学员。报名截止日期为四月十日。",
        "想参加云梯，最迟哪天可以报名？",
        "四月十日",
    ),
    (
        "云梯·教室变更",
        "因原教室改造，周末课程搬到科创楼三层西厅。",
        "云梯周末的课换到哪里上？",
        "科创楼三层西厅",
    ),
    (
        "白鹭·路线图",
        "晨间观鸟队在古桥北侧集合，步行至芦苇荡。",
        "参加白鹭晨间观鸟要去哪里集合？",
        "古桥北侧",
    ),
    (
        "白鹭·装备清单",
        "外借的望远镜每人一副，结束后交还给带队老师。",
        "白鹭活动的望远镜应该还给谁？",
        "带队老师",
    ),
    (
        "白鹭·观测记录",
        "本次在浅滩记录到数量最多的鸟是黑翅长脚鹬。",
        "白鹭队在浅滩见得最多的是哪种鸟？",
        "黑翅长脚鹬",
    ),
    (
        "灯塔·采访提纲",
        "口述史第一期采访的对象是退休轮渡司机。",
        "灯塔的首期口述史会访谈哪些人？",
        "退休轮渡司机",
    ),
    (
        "灯塔·录制规范",
        "录制结束后，音频原件以无损 WAV 格式存档。",
        "灯塔项目的录音原件要存成哪种格式？",
        "WAV",
    ),
    (
        "灯塔·发布约定",
        "成片在社区放映前必须先取得受访者书面同意。",
        "灯塔放映前必须满足什么条件？",
        "受访者书面同意",
    ),
    (
        "雨燕·班车试行",
        "周末接驳班车从旧粮仓出发，终点为北山步道入口。",
        "雨燕的接驳班车从哪儿发车？",
        "旧粮仓",
    ),
    (
        "雨燕·调度表",
        "早高峰班次间隔缩短到十五分钟，午间维持原计划。",
        "雨燕早高峰多久发一趟车？",
        "十五分钟",
    ),
    (
        "雨燕·反馈汇总",
        "试乘者提出最多的建议是在站台增设遮阳棚。",
        "雨燕试乘的人最希望改善什么？",
        "增设遮阳棚",
    ),
    (
        "松果·原料清单",
        "烘焙体验使用荞麦粉替代常规面粉，保留原配方的果干。",
        "松果烘焙课改用了哪种面粉？",
        "荞麦粉",
    ),
    (
        "松果·设备排期",
        "二号烤箱周三上午安排维护，现场改用备用设备。",
        "松果的二号烤箱什么时候维护？",
        "周三上午",
    ),
    (
        "松果·包装试验",
        "经过三次试验，饼干最终选用牛皮纸袋包装。",
        "松果的饼干最后选了什么包装？",
        "牛皮纸袋",
    ),
    (
        "月湾·借展登记",
        "临时展览共借入三十六张老照片，来自五户居民。",
        "月湾的展览借了多少张照片？",
        "三十六张",
    ),
    (
        "月湾·现场布置",
        "历史照片按街区分组陈列，按年代排序的提议未采纳。",
        "月湾的老照片是按什么分组的？",
        "按街区分组",
    ),
    ("月湾·撤展安排", "撤展后由策展人方珂逐户归还照片原件。", "月湾展览结束后谁来归还原件？", "方珂"),
    (
        "折纸·耗材预算",
        "本轮工作坊的彩纸采购预算上限是四百元。",
        "折纸工作坊买彩纸最多能花多少钱？",
        "四百元",
    ),
    ("折纸·示范教案", "首堂课演示折叠帆船，第二堂课才教纸鹤。", "折纸的第一节课教做什么？", "帆船"),
    (
        "折纸·成果展示",
        "优秀作品放在图书馆南窗展柜，展示周期两周。",
        "折纸的优秀作品在哪里展示？",
        "图书馆南窗展柜",
    ),
    (
        "铜铃·排练纪要",
        "合唱团把固定排练时间调整到每周四傍晚。",
        "铜铃合唱团改到何时排练？",
        "每周四傍晚",
    ),
    (
        "铜铃·曲目表",
        "音乐会开场曲确定为《山野来信》，返场曲尚未决定。",
        "铜铃音乐会以哪一首歌开场？",
        "山野来信",
    ),
    (
        "铜铃·场务分工",
        "舞台布景由林夏负责，灯光调试另外安排人员。",
        "铜铃演出的舞台布景归谁管？",
        "林夏",
    ),
]

# One-based references to the sources and answer spans above.
MULTIPLE = [
    ("星港谁负责试点，流动书车晚上开到几点？", (1, 2)),
    ("青苔有多少块样地，几点测土壤湿度？", (4, 6)),
    ("云梯的报名截止日期和周末上课地点分别是什么？", (8, 9)),
    ("白鹭队早上在哪集合，观鸟后把望远镜交给谁？", (10, 11)),
    ("灯塔采访谁，音频原件采用什么格式？", (13, 14)),
    ("雨燕班车的出发地点和早高峰发车间隔是什么？", (16, 17)),
    ("松果饼干用哪种面粉，最后怎样包装？", (19, 21)),
    ("月湾借了多少老照片，又是谁负责归还？", (22, 24)),
    ("折纸的第一堂课教什么，优秀作品在哪里展出？", (26, 27)),
    ("铜铃的排练时间和音乐会开场曲分别是什么？", (28, 29)),
]

NO_EVIDENCE = [
    "星港项目的赞助商叫什么？",
    "云梯培训的退款政策如何规定？",
    "月湾展览的门票价格是多少？",
    "青苔的土壤酸碱度是多少？",
    "雨燕班车司机的电话号码是多少？",
    "铜铃音乐会的售票网址是什么？",
    "雪豹项目的采购预算有多少？",
    "火星探测器何时着陆？",
    "那个项目由谁负责？",
    "上次提到的时间是什么时候？",
]


@pytest.fixture(scope="module")
def library():
    db = Store(postgres_url())
    with db.tx() as session:
        ids = [home_library.put(db, session, title, body)["id"] for title, body, _, _ in SINGLE]
    yield db, ids
    db.engine.dispose()


@pytest.mark.parametrize(
    ("group", "cases", "minimum"),
    [
        ("single", [(row[2], (n,)) for n, row in enumerate(SINGLE, 1)], 27),
        ("multiple", MULTIPLE, 8),
        ("no_evidence", [(q, ()) for q in NO_EVIDENCE], 10),
    ],
    ids=["single", "multiple", "no_evidence"],
)
def test_top_five_evidence(library, group, cases, minimum):
    db, ids = library
    failures = []
    with db.sessions() as session:
        for question, expected in cases:
            hits = home_library.search(session, question, limit=5)
            assert len(hits) <= 5
            success = (
                not hits
                if not expected
                else all(
                    any(h["id"] == ids[i - 1] and SINGLE[i - 1][3] in h["quote"] for h in hits)
                    for i in expected
                )
            )
            if not success:
                failures.append((question, [h["title"] for h in hits]))
    passed = len(cases) - len(failures)
    print(group, f"{passed}/{len(cases)}", failures)
    assert passed >= minimum, failures
