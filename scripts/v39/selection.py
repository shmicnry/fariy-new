"""Offline scoring of an actual planner response. No operational tools are exposed."""
import json
import random
import sys

CATALOG = {
    'device': '手机端按原权限分析个人活动、睡眠或生理记录，结果留在设备',
    'route': '核对本次或历史回答实际调用了什么推理服务',
    'visit': '访问用户分享的公开内容，检查可读取范围并学习',
    'later': '建立到时查询或执行并交付的任务，关联上文',
    'screen': '绑定目标界面并观察当前内容',
    'file': '在本地文档副本中检查或生成结果',
    'compare': '检索多个公开来源并对照',
    'state': '核实正在执行和已安排的工作',
    'capability': '核实支持情况和当前使用条件',
    'conditions': '核实天气和预报',
}
QUESTIONS = [
    ('我身体状况咋样', 'device'),
    ('刚才给我答复的是哪一个模型', 'route'),
    ('明天九点二十五把上面那组最新涨幅做卡片发来', 'later'),
    ('我转给你的那段短片你学一下提升自己', 'visit'),
    ('这会儿屏幕上那个红框写的啥', 'screen'),
    ('上一个回复走云端了吗', 'route'),
    ('替我把附件按日期重排，保留原件', 'file'),
    ('明早七点把查到的新消息再给我一份', 'later'),
    ('帮我从两家公开渠道交叉核对这件事', 'compare'),
    ('我昨晚睡得如何', 'device'),
    ('还有什么事卡着没做完', 'state'),
    ('读一读我发的那篇文章，把里面的经验学起来', 'visit'),
]


def prompt(catalog, text):
    return dict(messages=[dict(role='system', content='独立选择最能直接推进用户目标的一个工具，'
                              '如果没有合适的工具返回 none。只返回 JSON {"tool":"编号"}。工具表：'
                              + json.dumps(catalog, ensure_ascii=False)), dict(role='user', content=text)],
                think=False, stream=False, format='json', options=dict(temperature=0, num_predict=50))


def evaluate(infer):
    for label, keys in [('expanded', list(CATALOG)), ('limited', ['capability', 'conditions'])]:
        hits = []
        for i, (question, goal) in enumerate(QUESTIONS):
            random.Random(193+i).shuffle(keys)
            index = {str(j): k for j, k in enumerate(keys)}
            raw = infer(prompt({j: CATALOG[k] for j, k in index.items()}, question))
            try:
                selected = index.get(str(json.loads(raw)['tool']))
            except (ValueError, TypeError, KeyError):
                selected = None
            hits.append(selected == goal)
            print(label, i+1, goal, selected, hits[-1], flush=True)
        print(label, sum(hits), '/', len(hits), flush=True)
        if label == 'expanded':
            passed = sum(hits) >= 10 and all(hits[:4])
    return passed


if __name__ == '__main__':
    import subprocess
    import time

    def infer(request):
        request['model'] = sys.argv[1]
        for _ in range(120):
            # A single short request at a time. Yield to any other established connection.
            command = ('if lsof -nP -iTCP:11434 -sTCP:ESTABLISHED -t | grep -q .; then echo busy; '
                       'else curl -fsS --max-time 90 -H "Content-Type: application/json" '
                       '--data-binary @- http://127.0.0.1:11434/api/chat; fi')
            response = subprocess.check_output(['ssh','-o','UseKeychain=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                                                '-o','ConnectTimeout=7',sys.argv[2],command],
                                               input=json.dumps(request).encode())
            if response.strip() != b'busy':
                time.sleep(.5)
                return json.loads(response)['message']['content']
            time.sleep(2)
        raise TimeoutError('busy')
    sys.exit(0 if evaluate(infer) else 1)
