"""Private, opt-in defaults for a single game and editing context."""
import json
from pathlib import Path
import threading
from uuid import uuid4

import dataset
import game_spaces

LOCK=threading.RLock()
SCOPES=("batch","mask","export")
MODELS=("single_ben2","single_lite","single_u2","fuse_smart","fuse_vote","fuse_union")
SIZES=(256,512,1024)
KEYS={"batch":{"model","size"},"mask":{"base","radius","hardness","strength"},
      "export":{"sizes","percent","categories","named"}}


def validate(scope,settings):
    if not isinstance(settings,dict) or set(settings)!=KEYS[scope]:
        raise ValueError("设置项不完整或包含不支持的字段")
    def integer(key,lo,hi):
        return type(settings[key]) is int and lo<=settings[key]<=hi
    if scope=="batch":
        valid=settings["model"] in MODELS and type(settings["size"]) is int and settings["size"] in SIZES
    elif scope=="mask":
        valid=(integer("base",0,2) and integer("radius",1,100) and
               integer("hardness",0,100) and integer("strength",1,100))
    else:
        sizes=settings["sizes"]
        valid=(type(settings["categories"]) is bool and type(settings["named"]) is bool
               and integer("percent",50,98) and isinstance(sizes,list) and 1<=len(sizes)<=3
               and all(type(x) is int and x in SIZES for x in sizes) and sizes==sorted(set(sizes)))
    if not valid:
        raise ValueError("请检查模型、尺寸或笔刷取值")
    return dict(settings)


def preferences(root,scope,op="read",*,settings=None,revision=None):
    if not isinstance(scope,str) or scope not in SCOPES:
        raise ValueError("请指定有效场景")
    path=Path(root)/"out"/"_preferences"/(scope+".json")
    with LOCK:
        if path.is_symlink() or path.parent.is_symlink() or path.parent.resolve()!=path.parent.absolute():
            raise ValueError("偏好目录不可用")
        data=dict(space=game_spaces.TAG,scope=scope,revision="new",enabled=False,history=[],learning=False,recent=[])
        if path.exists():
            if path.stat().st_size>65536:
                raise ValueError("偏好文件过大")
            data=json.loads(path.read_text(encoding="utf8"))
            if (not isinstance(data,dict) or set(data)!={"space","scope","revision","enabled","history","learning","recent"}
                    or data["space"]!=game_spaces.TAG or data["scope"]!=scope
                    or not isinstance(data["revision"],str) or type(data["enabled"]) is not bool
                    or type(data["learning"]) is not bool or not isinstance(data["recent"],list)
                    or len(data["recent"])>5
                    or not isinstance(data["history"],list) or len(data["history"])>8):
                raise ValueError("偏好文件无效或属于其他游戏")
            for item in [*data["history"],*data["recent"]]:
                validate(scope,item)
        if op=="read":
            return data
        if op=="observe" and not data["learning"]:
            return data
        if op!="observe" and revision!=data["revision"]:
            raise RuntimeError("偏好已发生变化，请重新查看后再决定")
        history=data["history"]
        if op=="clear":
            path.unlink(missing_ok=True)
            return preferences(root,scope)
        if op=="observe":
            data["recent"].append(validate(scope,settings))
            del data["recent"][:-5]
        elif op in ("learn","pause"):
            data["learning"]=op=="learn"
            if op=="pause":
                data["recent"]=[]
        elif op=="save":
            new=validate(scope,settings)
            if not history or history[-1]!=new:
                history.append(new)
                del history[:-8]
            data["enabled"]=True
        elif op in ("enable","disable") and history:
            data["enabled"]=op=="enable"
            if op=="disable":
                data["learning"]=False
                data["recent"]=[]
        elif op=="rollback" and len(history)>=2:
            history.pop()
        else:
            raise ValueError("没有可用的偏好版本")
        data["revision"]=uuid4().hex
        path.parent.mkdir(parents=True,exist_ok=True)
        with dataset.atomic_path(path) as tmp:
            tmp.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
        return data


def suggestion(state):
    recent=state["recent"]
    if not state["learning"]:
        return None
    for settings in reversed(recent):
        if recent.count(settings)>=3 and (not state["history"] or settings!=state["history"][-1]):
            return settings
    return None
