import json
import re
from pathlib import Path
from .retrieval import ClauseIndex

ROOT = Path(__file__).resolve().parents[1]
CLAUSES = json.loads((ROOT / "data/clauses.json").read_text())
INDEX = {(r["file"][:2], r["ref"]): r for r in CLAUSES if r.get("kind")!="supplement"}
SEARCH = ClauseIndex(CLAUSES)
# Code, source references, triggering scene tags, action.
RULES = {
    "P01": ("未戴安全帽", ["2.1"], [], "正确佩戴完好的安全帽，将帽带系紧在下颏处。"),
    "P02": ("未穿反光背心", ["2.2"], ["道路施工", "夜间施工", "机械作业区", "车辆作业区"], "进入作业区前穿好反光背心。"),
    "P03": ("高处作业未系安全带", ["2.3"], [], "在高处作业前系挂安全带，并检查挂点。"),
    "M01": ("材料乱堆", ["3.1","3.2"], ["占用通道"], "按指定区域分类码放材料，设置标识牌并清出通道。"),
    "M02": ("堆料区无防护棚", ["3.3"], [], "在该堆放或加工区搭设双层防护棚，层间距至少 600 毫米。"),
    "C01": ("建筑垃圾未清运", ["4.3"], [], "分类收集至指定垃圾存放点，在 24 小时内清运。"),
    "C02": ("场容不整洁", ["4.1","4.2"], [], "清理散落物料和积水，保持道路畅通、作业面整洁。"),
    "S01": ("临边无防护", ["5.1"], [], "立即停止相关作业，在临边设置至少 1.2 米高的防护栏杆并挂安全网。"),
    "E01": ("电线私拉乱接", ["5.2"], [], "拆除私接线路，按一机一闸一漏保要求重新设置临时用电。"),
    "F01": ("动火作业无灭火器", ["5.3"], ["附近堆放易燃材料"], "在作业点 5 米内配备至少两具灭火器，落实审批和专人监护。"),
}
SCENES = sorted({s for _,_,scenes,_ in RULES.values() for s in scenes})
def group(ref):
    return INDEX["03", ref]

def grade(item):
    code = item["code"]
    name, refs, triggers, action = RULES[code]
    table = INDEX["02", "表2·"+name]
    _, base, aggravated = table["text"].split(" ｜ ")
    level = base[:2]
    if set(triggers).intersection(item.get("scenes", [])):
        level = aggravated.split("：")[-1][:2]
    sources = [INDEX["01", ref] for ref in refs] + [table]
    if code in ("P01", "C01", "M01"):
        sources += [group(r) for r in {"P01":["第二条","第三条"], "C01":["第二条","第四条"], "M01":["第五条"]}[code]]
    if code == "P01":
        level = "较大"
    hours = 24 if code == "C01" else {"一般":72,"较大":48,"重大":24}[level]
    sources.append(INDEX["02","表1·"+level+"隐患"])
    if level == "重大" and not action.startswith("立即"):
        action = "立即停止相关作业。" + action
    return dict(item, name=name, level=level, hours=hours, sources=sources, action=action)

def summary(items):
    return dict(hours=min(i["hours"] for i in items),
                owner="班组长" if all(i["code"].startswith("P") for i in items) else "项目负责人") if items else {}

def grams(text):
    text = re.sub(r"\s","",text)
    return set(zip(text,text[1:]))

def retrieve(question, limit=7):
    return SEARCH.search(question,limit)


def passage_answer(q):
    rows=retrieve(q,3)
    if not rows or len(grams(q)&grams(rows[0]["text"]+" "+rows[0]["ref"]))<3:
        return dict(answer="资料中没有找到足以回答该问题的条款。",sources=[])
    return dict(answer="相关条款原文："+rows[0]["text"],sources=rows)


def answer(q):
    """Extractive answers for normative questions, with linked grade and override rows."""
    def result(msg, sources=()):
        return dict(answer=msg, sources=list(sources))
    if any(k in q for k in ("罚款","罚金","扣工资","处罚金额")):
        return result("资料中没有相应的金额规定。")
    if "集团" in q:
        ref = re.search(r"第[零一二三四五六七八九十百\d]+条", q)
        if ref and ("03",ref[0]) not in INDEX:
            related = retrieve(q)
            if "安全带" in q: related = [INDEX["01","2.3"]]
            return result("集团规定共十条，没有所问条款。"+(related[0]["text"] if related else ""),[group("第十条")]+related[:1])
    for code, (name, _, triggers, _) in RULES.items():
        subject = {"P01":"安全帽","P02":"反光背心","C01":"建筑垃圾"}.get(code,name)
        if subject in q and any(k in q for k in ("等级","哪一级","多长","多久","存放","清运","几天","整改期限","属于什么")):
            aliases = {"机械作业区":"机械","车辆作业区":"车辆","夜间施工":"夜间","道路施工":"道路","占用通道":"占用","附近堆放易燃材料":"易燃"}
            scenes = [t for t in triggers if aliases[t] in q and not any(n+aliases[t] in q for n in ("非","没有","不在"))]
            item = grade(dict(code=code,scenes=scenes))
            msg = f"{name}按{item['level']}隐患处理，{item['hours']} 小时内整改。"
            if code == "P01": msg += "集团第三条统一按较大处理，依第二条执行从严规定。"
            if code == "C01": msg += "集团规定要求日产日清，现场存放不超过 24 小时。"
            if triggers and not scenes: msg += "以上为一般情形。从重条件见表 2。"
            return result(msg,item["sources"])
    work_refs = [("第八条",("下发","状态","确认","审核")),("第九条",("负责","责任人")),("第六条",("几张","截止","多处","两处")),("第七条",("包括","内容","字段"))]
    if "工单" in q:
        for ref,keys in work_refs:
            if any(k in q for k in keys):
                r=group(ref)
                return result(r["text"],[r])
    for level in ("重大","较大","一般"):
        if level+"隐患" in q and any(k in q for k in ("期限","多久","时间")):
            r=INDEX["02","表1·"+level+"隐患"]
            return result(r["text"],[r])
    if "防护棚" in q and any(word in q for word in ("搭设","哪些","要求","间距")):
        r=INDEX["01","3.3"]
        return result(r["text"],[r])
    return passage_answer(q)
