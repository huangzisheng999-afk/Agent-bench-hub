"""Package editable Penpot boards around pixel-true native Tk captures."""
from __future__ import annotations
from hashlib import blake2b
import os
from pathlib import Path
win_fonts = Path(os.environ["WINDIR"])/"Fonts"
from zipfile import ZipFile, ZIP_DEFLATED
import json
import uuid

from PIL import Image, ImageFont

P=Path(__file__).resolve().parent
E=P/"evidence"
REF=P/"bench-controls.penpot"
OUT=P/"Bench全局UI落地工作流.penpot"
NAME="Bench · 全局 UI 落地工作流"
NONE="00000000-0000-0000-0000-000000000000"
NS=uuid.UUID("e0a1db1c-906c-4c1b-a69c-4c9cfd40ade2")
I=dict(a=1,b=0,c=0,d=1,e=0,f=0)
BG="#eef2ed"; WHITE="#ffffff"; INK="#182a23"; MUTE="#42574d"
LINE="#c8d5c9"; WASH="#e5eee2"; DARK="#28493b"
WRITE=lambda z,p,v:z.writestr(p,json.dumps(v,ensure_ascii=False,separators=(",",":")))
uid=lambda key:str(uuid.uuid5(NS,key))
DATA={}

def box(x,y,w,h):
    return dict(x=x,y=y,width=w,height=h,x1=x,y1=y,x2=x+w,y2=y+h)

def obj(id,name,kind,x,y,w,h,parent,frame,page):
    return dict(id=id,name=name,type=kind,x=x,y=y,width=w,height=h,
                rotation=0,selrect=box(x,y,w,h),transform=I,transformInverse=I,
                points=[{"x":u,"y":v} for u,v in ((x,y),(x+w,y),(x+w,y+h),(x,y+h))],
                parentId=parent,frameId=frame,pageId=page,opacity=1,fills=[],strokes=[])

def ink(color):return dict(fillColor=color,fillOpacity=1)

class Page:
    def __init__(self,index,name):
        self.id=uid(f"page/{index}")
        self.name=name
        self.index=index
        self.objects={}
        self.root=obj(NONE,"Root Frame","frame",0,0,.01,.01,NONE,NONE,self.id)
        self.root["shapes"]=[]
        self.objects[NONE]=self.root
        self.flow=None

    def frame(self,key,title,x,y,w,h):
        o=obj(uid("frame/"+key),title,"frame",x,y,w,h,NONE,NONE,self.id)
        o.update(showContent=False,hideInViewer=False,fills=[ink(BG)],shapes=[])
        self.objects[o["id"]]=o
        self.root["shapes"].append(o["id"])
        return Art(self,o)

class Art:
    def __init__(self,page,frame):
        self.page=page
        self.frame=frame
    def add(self,name,kind,x,y,w,h):
        f=self.frame
        id=uid(f["id"]+"/"+str(len(f["shapes"])))
        o=obj(id,name,kind,f["x"]+x,f["y"]+y,w,h,f["id"],f["id"],self.page.id)
        self.page.objects[id]=o
        f["shapes"].append(id)
        return o
    def rect(self,x,y,w,h,fill=WHITE,r=0,border=None,name="底板"):
        o=self.add(name,"rect",x,y,w,h)
        o["fills"]=[ink(fill)] if fill else []
        if border: o["strokes"]=[dict(strokeColor=border,strokeOpacity=1,strokeWidth=1,strokeAlignment="inner",strokeStyle="solid")]
        for n in range(1,5):o[f"r{n}"]=r
        return o
    def label(self,x,y,content,size=17,color=INK,bold=False):
        p=f"{win_fonts}/"+("msyhbd.ttc" if bold else "msyh.ttc")
        w=ImageFont.truetype(p,round(size)).getlength(content)*1.17+12
        o=self.add(content,"text",x,y,w,size*1.3)
        opts=dict(lineHeight="1.2",fontStyle="normal",textTransform="none",textAlign="left",
            fontId="gfont-noto-sans-sc",fontSize=str(size),fontWeight="700" if bold else "400",
            fontVariantId="700" if bold else "regular",textDecoration="none",letterSpacing="0",
            fills=[ink(color)],fontFamily="Noto Sans SC")
        o.update(growType="auto-width",content=dict(type="root",verticalAlign="top",
                 children=[dict(type="paragraph-set",children=[dict(opts,type="paragraph",
                            children=[dict(opts,text=content)])])]))
        return o
    def snap(self,path,x,y,w=None,name=None):
        with Image.open(path) as im: sw,sh=im.size
        w=sw if w is None else w
        h=round(w*sh/sw)
        k=path.relative_to(P).as_posix()
        mid=uid("media/"+k)
        oid=uid("blob/"+k)
        if mid not in DATA:
            DATA[mid]=(path,oid,sw,sh)
        o=self.rect(x,y,w,h,None,name=name or path.stem)
        o["fills"]=[dict(fillOpacity=1,fillImage=dict(id=mid,width=sw,height=sh,mtype="image/png",keepAspectRatio=True))]
        o["blocked"]=True
        return o
    def chip(self,x,y,label,dest=None,w=146,primary=False):
        bg=DARK if primary else WHITE
        o=self.rect(x,y,w,38,bg,8,DARK if primary else LINE,"工作流动作 · "+label)
        t=self.label(x+12,y+8,label,15,WHITE if primary else DARK,True)
        if dest:
            self.link(o,dest)
            self.link(t,dest)
    def link(self,o,dest):
        assert self.page.index==0
        o["interactions"]=[dict(eventType="click",actionType="navigate",destination=uid("frame/"+dest),preserveScroll=False)]

    def panel_header(self,kicker,title,note):
        self.label(28,20,kicker,13,DARK,True)
        self.label(28,40,title,30,INK,True)
        self.label(28,85,note,15,MUTE)


def package():
    summer=json.loads((E/"summer-rainy/captures.json").read_text(encoding="utf8"))
    spring=json.loads((E/"spring-sunny/captures.json").read_text(encoding="utf8"))
    base=json.loads((E/"baseline/captures.json").read_text(encoding="utf8"))
    assert spring["positions"]==summer["positions"]==base["positions"]
    checks=json.loads((E/"dial-verification.json").read_text(encoding="utf8"))

    flow=Page(0,"00 · 全局流程与真实窗口")
    guide=flow.frame("start","00 · 工作流入口",0,0,1520,1020)
    flow.flow=dict(id=uid("flow/start"),name="Bench · 实装后的全局工作流",startingFrame=guide.frame["id"])
    guide.panel_header("AGENT RUNTIME MONITOR  /  IMPLEMENTATION DESIGN",
                       "Bench 全局 UI · 落地工作流",
                       "取样：现有 Windows/Tk 界面 + 隔离数据夹具。保留四个实际入口，不新增不存在的页面。")
    guide.rect(28,134,1464,144,DARK,14)
    guide.label(51,155,"冻结原 UI   →   替换语义色与规定装饰槽   →   真实 Tk 渲染   →   设计 / 实现同图验收",28,WHITE,True)
    guide.label(51,216,"图上按钮用于串看现有状态，不属于产品新功能。画板内窗口按原截图物理像素 1:1 放置。",17,"#e2eee5")
    lanes=(
       ("01  Agent 监控","聚合筛选 / 本机范围 / 任务历史 → 已有详情抽屉",
        (("概览和列表","agent"),("本机范围","desktop"),("停靠详情","detail"),("筛选无结果","agent-empty"))),
       ("02  实时监控","同一一级入口：本机 Agent 与运行现场；工具打开既有原生窗口",
        (("本机 Agent","live"),("运行现场","run"),("工具调用","tool-dialog"),("缺数据","live-missing"))),
       ("03  多 Agent 协作","保留当前未启用空态，不画虚构节点或在线状态",
        (("现有空态","collab"),)),
       ("04  模型与 Agent","保留当前只读快照布局；不新增模型编辑、API Key 或保存",
        (("只读快照","models"),)),
    )
    for i,(title,summary,buttons) in enumerate(lanes):
        x,y=28+(i%2)*744,305+(i//2)*216
        guide.rect(x,y,720,193,WHITE,14,LINE,"工作面 · "+title)
        guide.label(x+18,y+16,title,22,INK,True)
        guide.label(x+18,y+58,summary,15,MUTE)
        for j,(label,dest) in enumerate(buttons):
            guide.chip(x+18+j*166,y+122,label,dest,w=154,primary=(j==0))
    guide.label(30,750,"验收面板",22,INK,True)
    for j,(title,body) in enumerate((
        ("01 / 季节对照","同一夹具：旧版、春晴、夏雨；界面不换序。"),
        ("02 / 表盘精度","四档 DPI / A-B / 像素与图层顺序。"),
        ("03 / 组合矩阵","4 季 × 6 天气；色彩与材质分离。"),
    )):
        x=30+j*487
        guide.rect(x,793,464,119,WASH,10,LINE,"画板导航提示")
        guide.label(x+14,809,title,18,INK,True)
        guide.label(x+14,847,body,15,MUTE)
    guide.label(31,953,"范围：正式 Bench 未修改。外观设置、旧 Benchmark 页及未挂载控件不冒充当前 UI。",15,MUTE)

    links={
      "agent": (("任务详情","detail"),("本机范围","desktop"),("筛选无结果","agent-empty")),
      "detail": (("时间线","timeline"),("窄窗覆盖","detail-compact"),("关闭详情","agent")),
      "timeline": (("回到详情","detail"),("返回列表","agent")),
      "desktop": (("打开任务","detail"),("返回概览","agent")),
      "detail-compact": (("恢复宽窗","detail"),("关闭详情","agent")),
      "agent-empty": (("清空筛选","agent"),),
      "live": (("向下滚动","live-bottom"),("运行现场","run"),("窗口未知","live-missing")),
      "live-bottom": (("打开工具调用","tool-dialog"),("返回顶部","live")),
      "tool-dialog": (("关闭工具窗口","live-bottom"),),
      "run": (("运行详情区","run-bottom"),("任务总结","detail"),("切回本机","live")),
      "run-bottom": (("工具调用","tool-dialog"),("返回顶部","run"),("任务总结","detail")),
      "live-missing": (("恢复夹具数据","live"),("运行现场","run")),
      "collab": (("回 Agent 监控","agent"),),
      "models": (("回实时监控","live"),),
    }
    routes=(("live",109),("agent",150),("collab",191),("models",234))
    for j,(key,m) in enumerate(spring["screens"].items(),1):
        x,y=(j%4)*1628,(j//4)*1170
        iw,ih=m["size"]
        board=flow.frame(key,f"{j:02} · {m['title']}",x,y,max(iw+56,1040),ih+176)
        board.panel_header(f"原生 TK  /  {m['route'].upper()}  /  {iw} × {ih} 物理像素",
                           m["title"],"春 · 晴 / A 轻光　　原生窗口 1:1；上方按钮只用于浏览工作流。")
        board.chip(28,114,"返回流程入口","start",138,True)
        for k,(label,dest) in enumerate(links[key]):
            board.chip(188+k*155,114,label,dest,140)
        board.snap(E/"spring-sunny"/m["file"],28,163,name="真实 Tk 窗口 · "+key)
        if iw>1000 and key!="tool-dialog":
            for dest,yy in routes:
                button=board.rect(47,163+yy,194,35,None,0,name="原 UI 导航热点")
                # Minimum nonzero opacity keeps the original window visible.
                button["fills"]=[dict(fillColor="#ffffff",fillOpacity=.003)]
                board.link(button,dest)

    compare=Page(1,"01 · 原 UI ↔ 落地对照")
    for i,key in enumerate(("live","run","agent","detail","collab","models")):
        titles=base["screens"][key]
        f=compare.frame("compare/"+key,titles["title"],(i%2)*1845,(i//2)*1345,1800,1270)
        f.panel_header("视觉回归  /  前后同一测试数据",
            titles["title"],"三张图按同一比例缩放用于差异对照；整机 1:1 位于 00 页。")
        for j,(folder,label) in enumerate((("baseline","现有基线"),("spring-sunny","春 · 晴"),("summer-rainy","夏 · 雨"))):
            f.label(28+j*590,139,label,20,INK,True)
            f.snap(E/folder/titles["file"],28+j*590,181,564,
                   name="当前源码实际窗口 · "+label)
        f.rect(28,589,1744,595,WHITE,14,LINE,"落地审查")
        f.label(49,617,"核对事项",22,INK,True)
        for j,(s,t) in enumerate((
            ("01 · 位置","原生窗口和工作区不重新排版，保留控件顺序、原滚动和真实数据。"),
            ("02 · 语义","警告、失败、禁用、未知依照数据变化，不由天气驱动。"),
            ("03 · 动效","晴天只转八束光芒，读数、刻度、轴心与数据针独立。"),
            ("04 · 验收","同夹具比对布局与业务状态；无源码绑定的设计不标记为已落地。"),
        )):
            f.label(50,679+j*105,s,19,DARK,True)
            f.label(224,680+j*105,t,18,MUTE)

    dial=Page(2,"02 · 精密仪表与实现合同")
    f=dial.frame("dial","精密表盘 · 实际 DPI 与 A/B",0,0,1430,1230)
    f.panel_header("TK / PILLOW   ·   DIAL",
        "精密表盘 · 不从预览图反推像素","直接使用现役 Dial 几何和真实渲染路径；数值由数据决定。")
    f.snap(E/"dial-precision.png",28,119)
    for j,line in enumerate((
       "速度盘 220° / 容量环 260°；45 刻度（5 主、40 次），端点、峰标与原刻度公式一致。",
       "校准：42.6 / 150 → 28.4% → 137.52°；整机采样沿用自动量程，例 42.6 / 200 → 21.3%。",
       "合成：底图/刻度 → 进度 → 暖光与太阳 → 原针/轴/峰标 → Tk 读数和状态；不烘焙数字。",
       "A 默认束半宽 2.1 逻辑 px；B 3.5；晴天 Logo 原色，只有八芒 6 秒一圈 / ≤12 fps。",
       "光束按实际针角贯轴；隐藏、滚出、后台、减动态时停。成本表、时间环和上下文不加太阳。",
       "取绘制档位 100 / 125 / 150 / 200%，使用现役设备像素大小和 SSAA；不做 CSS 二次缩放。",
       f"单机位图 CPU（272 逻辑 px、200%）P95 {checks['bitmapOnlyMs200Pct272Logical']['p95']} ms；不是整窗性能承诺。",
    )):
        f.label(34,840+j*46,line,18,INK if j<5 else MUTE,j==1)

    palette=Page(3,"03 · 四季 × 六天气与验收")
    p=palette.frame("matrix","组合矩阵 · 24 组",0,0,1560,1400)
    p.panel_header("组合验收   /   SEASON × WEATHER",
        "4 季 × 6 天气 · 各自独立","颜色只由季节角色控制，天气只画外沿槽；不借雷、雪、阴代表错误、等待或空态。")
    p.snap(E/"dial-season-weather.png",28,115)
    p.label(30,1230,"真实数据场景：零值 ≠ 缺值；仅速度盘可转太阳，82% 仍触发上下文警告语义。",19,INK,True)
    p.label(30,1272,"测试门：量程/针角/读数锚点、焦点/滚动、减动态、位图耗时、Windows 混合 DPI。",18,MUTE)
    p.label(30,1314,"矩阵图已实际光栅化；跨屏/长稳和实际安装包验收仍须运行。",16,MUTE)

    with ZipFile(REF) as z:
        man=json.loads(z.read("manifest.json"))
        meta=json.loads(z.read(f"files/{man['files'][0]['id']}.json"))
    fid=uid("file")
    features=meta["features"]
    meta.update(id=fid,name=NAME,revn=0,vern=0,isShared=False)
    meta.pop("tokensSource",None)
    man=dict(type="penpot/export-files",version=1,generatedBy="bench-native-workflow/1.0",
             referer="bench-native-workflow",files=[dict(id=fid,name=NAME,features=features)],relations=[])
    root="files/"+fid
    with ZipFile(OUT,"w",ZIP_DEFLATED) as z:
        WRITE(z,"manifest.json",man)
        WRITE(z,root+".json",meta)
        for page in (flow,compare,dial,palette):
            pref=root+"/pages/"+page.id
            data=dict(id=page.id,index=page.index,name=page.name,background="#dde5dc")
            if page.flow:data["flows"]={page.flow["id"]:page.flow}
            WRITE(z,pref+".json",data)
            for k,o in page.objects.items():
                assert all(k in page.objects for k in o.get("shapes",[]))
                assert all(v["destination"] in page.objects for v in o.get("interactions",[]))
                WRITE(z,pref+"/"+k+".json",o)
        for mid,(path,oid,w,h) in DATA.items():
            blob=path.read_bytes()
            WRITE(z,root+"/media/"+mid+".json",dict(
                id=mid,mediaId=oid,name=path.stem,isLocal=True,mtype="image/png",width=w,height=h))
            WRITE(z,"objects/"+oid+".json",dict(id=oid,
                hash="blake2b:"+blake2b(blob,digest_size=32).hexdigest(),size=len(blob),
                bucket="file-media-object",contentType="image/png"))
            z.writestr("objects/"+oid+".png",blob)
    with ZipFile(OUT) as z: assert z.testzip() is None
    print(OUT,len(DATA),"embedded native UI samples",OUT.stat().st_size)

if __name__=="__main__": package()
