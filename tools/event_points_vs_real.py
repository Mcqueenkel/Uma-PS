"""Event points, bonuses and coins of real careers (MQA recordings) vs story_event.settle_career. Run from the repo root."""
import sys,os,json,glob,collections; sys.path.insert(0,"server"); os.environ["UMA_REGION"]="global"
from app.handlers import story_event as S
from app import patch,region,state
region.CURRENT_REGION.set("global")
L=os.environ.get("UMA_API_LIBRARY","../Mcqueen Uma auto/uma_runtime/api_library")+"/"; ok=collections.Counter(); O=None
for l in open(L+"load/index.jsonl",encoding="utf-8"):
    if '"RES"' in l[:120]: O=json.loads(l)["data"].get("data") or O   # an error reply has none
for c in O["support_card_list"]:
    if c["support_card_id"] in (30129,30133): c["limit_break_count"]=0   # limit broken after those events
for f in glob.glob(L+"single_mode*/finish*.jsonl"):
    for l in open(f,encoding="utf-8"):
        x=json.loads(l)
        if x["direction"]!="RES": continue
        d=x["data"].get("data") or {}; q=d.get("single_mode_finish_common") or d; s=q.get("story_event_info")
        if not s: continue
        tc=max(q["trained_chara"],key=lambda t:t["trained_chara_id"]); patch._servertime=lambda t=int(x["ts"]):t
        # an uma had the stars her newest veteran of that day shows
        star={t["card_id"]:t["rarity"] for t in sorted(q["trained_chara"],key=lambda t:t["trained_chara_id"])}
        umas=[dict(c,rarity=star.get(c["card_id"],c["rarity"])) for c in O["card_list"]]
        g=S.settle_career({"item_list_state":[],"card_collection":umas,"support_card_collection":O["support_card_list"]},dict(tc),1,{}); ok["n"]+=1
        if g is None: ok["none"]+=1; continue
        for k in s["add_point_info"]: ok[k]+=g["add_point_info"][k]==s["add_point_info"][k]
        ok["base coins"]+=g["training_reward_list"][0]==s["training_reward_list"][0] and g["additional_training_reward_list"]==s["additional_training_reward_list"]
        ok["bonus 20+"]+=len(g["training_reward_list"])>1; ok["keys"]+=set(g)==set(s)
        ok["coins banked"]+=g["event_user_info"]["roulette_coin_num"]==sum(r["item_num"] for r in g["training_reward_list"]+g["additional_training_reward_list"])
print(ok)
sys.exit(any(ok[k] != ok["n"] for k in ("total", "card_bonus", "support_card_bonus", "nickname_bonus", "win_num_bonus", "base coins")))
