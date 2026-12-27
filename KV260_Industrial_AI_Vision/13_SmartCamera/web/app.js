/* 令牌只读 fragment 或当前标签 sessionStorage，所有业务调用使用 Authorization。
   不加载外站字体、图片、脚本或遥测。模型名称、类别、文件名始终写 textContent。 */
(() => {
  "use strict";
  const fragment = location.hash.slice(1);
  history.replaceState(null, "", "/");
  const storageKey = "kvi.camera.local.18889";
  let token = /^[a-f0-9]{64}$/.test(fragment) ? fragment : "";
  try {
    if (token) sessionStorage.setItem(storageKey, token);
    else token = sessionStorage.getItem(storageKey) || "";
  } catch (_) { /* 隐私窗口禁用存储时仍可使用本页内存 */ }

  const $ = (id) => document.getElementById(id);
  const text = (id, value) => { $(id).textContent = String(value); };
  const on = (id, event, fn) => $(id).addEventListener(event, fn);
  const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms));
  const validNum = (v) => typeof v === "number" && Number.isFinite(v);
  const fixed = (v, n=1) => validNum(v) ? v.toFixed(n) : "—";
  const pct = (v) => validNum(v) ? (v>=0.9995 ? "≥99.9%" : (v*100).toFixed(1) + "%") : "—";
  const ms = (v) => validNum(v) ? v.toFixed(2) + " ms" : "—";
  const prettyName = (s) => String(s || "").replace(/^([0-9]+)_/,"$1 · ");
  const toJpg = (s) => "data:image/jpeg;base64," + s;
  const industrial = new Set(["arm19","dpu19","v21"]);
  const short = {arm19:"ARM · 19 类",dpu19:"DPU · 19 类",v21:"V21 · 19 类",sample:"示例分类",yolo:"YOLOv3",yolo8lab:"YOLOv8n 研究"};
  const statuses = {idle:"待启动",starting:"初始化",running:"运行中",stopping:"释放中",stopped:"已停止",done:"已完成",error:"需检查"};
  const msg = {
    arm19:"ARM CPU · 公司 19 类整图分类",
    dpu19:"官方 DPU · 公司 19 类整图分类",
    v21:"自研 RTL · 公司 19 类整图分类",
    sample:"板端示例 · 通用图像分类",
    yolo:"YOLO · 按模型实际检测结果定位",
    yolo8lab:"公开研究 · AGPL-3.0 · 仅限内置示例"
  };
  const ui = {
    mode:"image", source:"demo_image", selectedName:"", state:null, busy:false, conn:false,
    activeRun:"", ownRun:"", localUrl:null, localFeed:"", fedRun:"", renderedFrame:"", renderedLog:"",
    previewEpoch:0, sourceEpoch:0, suppressPrevious:false, fetchLock:false, exportLock:false,
    batch:[], batchRun:"", batchStart:0, batchElapsed:"", expired:false, initial:true, inputReady:false, staticPreviews:{}, loadedOptions:""
  };

  function notify(message) {
    $("notice").hidden = !message;
    text("notice", message || "");
  }
  function connection(up) {
    ui.conn = up;
    $("linkDot").className = up ? "up":"down";
    text("online",up ? "服务在线":ui.expired ? "未授权":"连接中断");
    enable();
  }
  function failAuth() {
    ui.expired = true;
    try { sessionStorage.removeItem(storageKey); } catch (_) {}
    token="";
    connection(false);
    notify("需要重新登录。请从本机的“10_启动智能相机”入口打开，不要把带身份信息的网址发给他人。");
  }

  async function api(path, options={}, binary=false) {
    if (!token || ui.expired) throw new Error("请重新打开授权入口。");
    const ctrl = new AbortController();
    const tid = setTimeout(()=>ctrl.abort(), binary ? 120000 : 30000);
    try {
      const headers = Object.assign({}, options.headers, {Authorization:"token " + token});
      const res = await fetch("/api/" + path, Object.assign({},options,{
        headers,cache:"no-store",credentials:"omit",redirect:"error",signal:ctrl.signal
      }));
      if (res.status===401 || res.status===403) {
        failAuth(); throw new Error("会话失效，请重新打开授权入口。");
      }
      if (!res.ok) {
        const item = await res.json().catch(()=>({}));
        const e = new Error(item.error || "请求暂未完成，请检查服务。");
        e.status=res.status; throw e;
      }
      if(path==="latest") showClockStatus(res.headers.get("date"));
      return binary ? await res.blob() : await res.json();
    } catch(e) {
      if(e.name==="AbortError") throw new Error("等待超时，请检查板端连接。");
      if(e instanceof TypeError) throw new Error("无法连接板端服务，请检查 SSH 转发。");
      throw e;
    } finally { clearTimeout(tid); }
  }
  const post = (path, body={}) => api(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const upload = (path, blob, headers={}) => api(path,{method:"POST", headers:Object.assign({"Content-Type":"application/octet-stream"},headers),body:blob});
  async function guarded(fn) {
    if(ui.busy) return;
    ui.busy=true; enable(); notify("");
    try { await fn(); }
    catch(e) { if(!ui.expired) notify(e.message); }
    finally { ui.busy=false; enable(); }
  }
  function enable() {
    const s=ui.state, active=!!s?.running, idle=ui.conn && !ui.busy && !active && !s?.locked;
    $("options").disabled=!idle;
    $("rescan").disabled=!idle;
    const lab=$("models").value==="yolo8lab";
    $("pick").disabled=lab;
    document.querySelector('[data-source="camera"]').disabled=lab;
    $("start").disabled=!idle || !$("models").value || !ui.inputReady || (lab && !ui.source.startsWith("demo_")) ||
      (ui.source==="camera" && !$("cameraList").value);
    $("stopBtn").disabled=!ui.conn || !active || s?.status==="stopping";
    const canBatch=ui.batchRun && s?.run_id===ui.batchRun && s.status==="done" &&
      s.settings?.source==="image_batch" && ui.batch.length===s.processed;
    $("batchCsv").hidden=!canBatch;
    $("batchCsv").disabled=!canBatch || !idle || ui.exportLock;
    $("csv").disabled=!ui.conn || ui.exportLock || !s?.history_count;
    $("zip").disabled=!ui.conn || ui.exportLock || !s?.image_count;
  }
  function modelInfo() {
    const id=$("models").value, lab=id==="yolo8lab", det=id==="yolo" || lab, ind=industrial.has(id);
    text("modelHint",$("models").selectedOptions[0]?.textContent.includes("本机 CPU 验证") ? "Windows CPU · 19 类软件验证" : msg[id] || "后端暂不可用，请确认部署后刷新。");
    $("reviewConfig").hidden=det;
    $("focusLabel").hidden=$("focus").hidden=!ind;
    text("reviewHint",ind ? "每个编号须为 0–18，用逗号分开。复核由人工确认。":"低于阈值的样本由人工复核。");
    text("sourceHint",lab ? "仅限公开样图和示例视频。切换模型后可用其他来源。" : ui.mode==="video" ? "MP4、WebM 等浏览器可解码视频，本机每 0.1 秒取一帧。":"可多选 1–128 张 JPG、PNG、BMP，每张 ≤ 8 MiB。");
    const hint=lab ? "COCO 80 类公开研究演示。检测阈值 0.25，同类 NMS 的 IoU 为 0.45。":det ? "有目标的帧列入复核。框只表示模型实际检出的目标。":
      ind && ui.source.startsWith("demo_") ? "公开示例只验证输入与推理流程，不计入卷材分类准确率。" :
      ind ? "整图分类不生成定位框，也不自动判定合格。":"该示例模型用于通用分类，不能作为工业缺陷判据。";
    if (!ui.renderedFrame) text("interpretation",hint);
    ruleSummary();
  }
  function ruleSummary() {
    const th=$("threshold").value+"%";
    text("thresholdLabel",th);
    text("ruleSummary","低于 "+th + (industrial.has($("models").value) && $("focus").value.trim() ? " 或关注类别":""));
  }
  function fillOptions(s,force=false) {
    const key=JSON.stringify([s.models,s.devices]);
    if(!force && key===ui.loadedOptions) return;
    const previous=$("models").value;
    $("models").replaceChildren();
    Object.entries(s.models).forEach(([id,name])=> $("models").append(new Option(name,id)));
    if(!Object.keys(s.models).length) $("models").append(new Option("暂未找到可用模型",""));
    if(previous in s.models) $("models").value=previous;
    else if("dpu19" in s.models) $("models").value="dpu19";
    else if("v21" in s.models) $("models").value="v21";
    else if("arm19" in s.models) $("models").value="arm19";
    const oldCamera=$("cameraList").value;
    $("cameraList").replaceChildren();
    s.devices.forEach(dev=>$("cameraList").append(new Option(dev.name,dev.id)));
    if(!s.devices.length) $("cameraList").append(new Option("未连接可用 USB 相机",""));
    else if(s.devices.some(d=>d.id===oldCamera)) $("cameraList").value=oldCamera;
    text("cameraHint",s.devices.length ? "开始时打开所选设备，停止时释放。":"请检查 UVC 设备与读写权限，或选择公开视频进行验证。");
    ui.loadedOptions=key;
    modelInfo();
  }

  function clearResult() {
    ui.previewEpoch++;
    ui.renderedFrame="";
    $("outEmpty").hidden=false;
    $("output").hidden=true;
    $("frameNo").hidden=true;
    document.querySelector('[data-zoom="out"]').disabled=true;
    text("outType","等待推理");text("outPrompt","尚未开始检测");
    text("classification","等待检测");$("classification").title="";
    text("confidence","—");text("kindTitle","预测类别");
    $("flagged").hidden=true;
    ["preTime","modelTime","postTime","fps","latency"].forEach(k=>text(k,"—"));
    text("processed",0);text("reviewed",0);text("saved","已留样 0 张");text("objectCount","当前任务");
    $("totals").hidden=true;
    modelInfo();
  }
  function resetSource() {
    ui.batch=[];ui.batchRun="";
    ui.sourceEpoch++; ui.suppressPrevious=true; ui.inputReady=false;
    clearResult();
    $("raw").hidden=true; $("raw").removeAttribute("src"); $("rawEmpty").hidden=false;
    $("dimensions").hidden=true;
    document.querySelector('[data-zoom="raw"]').disabled=true;
    text("status","待启动"); $("status").dataset.mode="idle";
    text("message","输入就绪后，点击开始推理");
  }
  function showRaw(src, w, h) {
    $("raw").src=src;
    $("raw").hidden=false; $("rawEmpty").hidden=true;
    text("dimensions",w+" × "+h);
    $("dimensions").hidden=false;
    document.querySelector('[data-zoom="raw"]').disabled=false;
  }
  function releaseClip() {
    if (ui.localUrl) {
      $("localVideo").pause();
      $("localVideo").removeAttribute("src");
      $("localVideo").load();
      URL.revokeObjectURL(ui.localUrl);
      ui.localUrl=null;
    }
  }
  function chooserUI() {
    const camera=ui.mode==="camera", video=ui.mode==="video";
    document.querySelectorAll("[data-source]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.source===ui.mode)));
    $("fileArea").hidden=camera; $("cameraArea").hidden=!camera;
    $("useDemo").hidden=ui.source.startsWith("demo_");
    text("fileName",ui.selectedName||(video ? "公开示例 · 12 秒 / 10 FPS":"公开示例 · 公交车"));
    text("sourceLabel",camera ? "USB 实时采集":video ? "视频文件输入":"图片文件输入");
    $("pick").querySelector("span").textContent=video?"选择视频":"上传图片";
    text("sourceHint",video ? "MP4、WebM 等浏览器可解码视频，本机每 0.1 秒取一帧。":"可多选 1–128 张 JPG、PNG、BMP，每张 ≤ 8 MiB。");
    $("start").querySelector("span").textContent=camera?"打开相机并推理":ui.batch.length?"开始抽检 "+ui.batch.length+" 张":"开始推理";
    $("stopBtn").querySelector("span").textContent=camera?"关闭相机":"停止";
    modelInfo();
  }
  async function choose(mode) {
    releaseClip();
    ui.mode=mode;ui.source=mode==="image"?"demo_image":mode==="video"?"demo_video":"camera";
    ui.selectedName="";
    resetSource(); chooserUI();
    if(mode==="camera"){
      ui.inputReady=!!$("cameraList").value;
      text("message",ui.inputReady?"点击开始，才会打开所选 USB 相机。":"尚未发现相机，可选视频文件验证。");
      return;
    }
    const key=mode==="video"?"video.jpg":"demo.jpg", thisEpoch=ui.sourceEpoch;
    if(!ui.staticPreviews[key]) ui.staticPreviews[key]=URL.createObjectURL(await api(key,{},true));
    const img=new Image();img.src=ui.staticPreviews[key];await img.decode();
    if(thisEpoch!==ui.sourceEpoch) return;
    showRaw(img.src,img.naturalWidth,img.naturalHeight);
    ui.inputReady=true;
    text("message",$("models").value==="yolo8lab"?"公开示例 · 演示 COCO 目标框，不用于卷材判定。":mode==="video"?"文件输入 · 120 帧公开片段，未启用相机":"文件输入 · 当前为公开示例，可替换为卷材图片");
  }

  // 本地视频用当前浏览器解码。服务端不接收用户文件路径、网络流地址或任意管线文本。
  function mediaEvent(video, event, change) {
    return new Promise((resolve,reject)=>{
      const clear=()=>{clearTimeout(timer);video.removeEventListener(event,ok);video.removeEventListener("error",bad);};
      const ok=()=>{clear();resolve();};
      const bad=()=>{clear();reject(new Error("当前浏览器无法读取该视频，请尝试 MP4 或 WebM。"));};
      const timer=setTimeout(bad,12000);
      video.addEventListener(event,ok,{once:true});video.addEventListener("error",bad,{once:true});
      try {change();} catch (_){bad();}
    });
  }
  function clipCanvas() {
    const v=$("localVideo"), c=document.createElement("canvas");
    const scale=Math.min(1,1920/Math.max(v.videoWidth,v.videoHeight));
    c.width=Math.max(1,Math.round(v.videoWidth*scale)); c.height=Math.max(1,Math.round(v.videoHeight*scale));
    c.getContext("2d").drawImage(v,0,0,c.width,c.height);
    return c;
  }
  async function pickFile(input, video) {
    const files=Array.from(input.files), file=files[0]; input.value=""; if(!file) return;
    resetSource();
    if(!video) {
      if(files.length>128) throw new Error("每批最多 128 张，请分批抽检。");
      if(files.some(f=>!f.size || f.size>8*1024*1024)) throw new Error("存在空图片或大于 8 MiB 的图片，请重新选择。");
      const loaded=await upload("image",file);
      ui.source=files.length>1?"image_batch":"upload_image";
      if(files.length>1) ui.batch=files;
      showRaw(toJpg(loaded.preview),loaded.width,loaded.height);
    } else {
      releaseClip();
      const v=$("localVideo"); ui.localUrl=URL.createObjectURL(file);
      await mediaEvent(v,"loadeddata",()=>{v.muted=true;v.src=ui.localUrl;v.load();});
      if(!Number.isFinite(v.duration) || v.duration<=0 || !v.videoWidth || !v.videoHeight) throw new Error("该文件没有可用视频轨。");
      ui.source="browser_video";
      const c=clipCanvas();
      showRaw(c.toDataURL("image/jpeg",.85),c.width,c.height);
    }
    ui.inputReady=true;ui.selectedName=ui.batch.length ? files.length+" 张 · "+file.name:file.name;chooserUI();
    text("message",video?"视频文件输入 · 单次最多 10000 帧，长边限 1920 像素":ui.batch.length?"多图抽检 · 同批只加载一次模型，CSV 帧序号对应文件选择顺序":"图片文件输入 · 推理使用上传的原始编码");
  }
  // 一个请求只传已选原图的字节、顺序号和长度。浏览器不转码，模型初始化时可先传第一包。
  // 最多 32 张且总计不超过 8 MiB。出错直接停止，不自动重传，避免产生重复记录。
  async function feedBatch(run) {
    const list=ui.batch;
    try {
      for(let i=0;i<list.length && ui.localFeed===run;){
        let n=0,j=i;
        while(j<list.length && j-i<32 && n+list[j].size<=8*1024*1024){n+=list[j].size;j++;}
        if(i===j)throw new Error("图片超过单包上限。");
        const part=list.slice(i,j);
        const ack=await upload("images",new Blob(part),{"X-Run-Id":run,
              "X-Batch-Position":String(i+1),"X-Image-Bytes":part.map(f=>f.size).join(",")});
        if(!ack.accepted || ack.position!==j) throw new Error("返回的图片序号异常，已请求停止。");
        i=j;
      }
    } catch(e) {
      if(ui.localFeed===run) {
        notify(e.message);
        await post("stop",{run_id:run}).catch(()=>{});
      }
    } finally {if(ui.localFeed===run)ui.localFeed="";}
  }
  async function feed(run) {
    const v=$("localVideo");
    let i=0;
    try {
      while(ui.localFeed===run && i/10 < v.duration && i<10000) {
        const t=i/10;
        if(Math.abs(v.currentTime-t)>.001) await mediaEvent(v,"seeked",()=>{v.currentTime=t;});
        const canvas=clipCanvas();
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg",.95));
        if(!blob) throw new Error("本机视频帧转码失败。");
        while(ui.localFeed===run) {
          try {await upload("frame",blob,{"X-Run-Id":run,"X-Media-Time":String(t)});break;}
          catch(e){if(e.status!==409)throw e;await delay(75);}
        }
        i++;
      }
      if(ui.localFeed===run) await post("finish",{run_id:run});
    } catch(e) {
      if(ui.localFeed===run){
        notify(e.message);
        await post("stop",{run_id:run}).catch(()=>{});
      }
    } finally {if(ui.localFeed===run) ui.localFeed="";}
  }
  function classSettings() {
    if (!industrial.has($("models").value) || !$("focus").value.trim()) return [];
    const raw=$("focus").value.trim().split(/[\s,，]+/).filter(Boolean);
    if(raw.some(t=> !/^\d{1,2}$/.test(t)||Number(t)>18)) throw new Error("关注类别请输入 0 到 18 的整数，用逗号分隔。");
    return Array.from(new Set(raw.map(Number)));
  }
  async function start() {
    const payload={model_id:$("models").value,source:ui.source,device:ui.source==="camera"?$("cameraList").value:"",
      min_confidence:Number($("threshold").value)/100, review_classes:classSettings(),save_mode:$("saveMode").value};
    if(ui.source==="image_batch") {
      if(ui.batch.length<2)throw new Error("请重新选择这一批图片。");
      payload.max_frames=ui.batch.length;
      ui.batchStart=performance.now();ui.batchElapsed="";
    }
    const r=await post("start",payload);
    // 新任务开始后，丢弃上次空闲查询迟到的响应。运行编号始终以服务端的回执为准。
    ui.sourceEpoch++; firstRefresh=performance.now();
    ui.batchRun=ui.source==="image_batch"?r.run_id:"";
    ui.ownRun=r.run_id;ui.activeRun=r.run_id;ui.suppressPrevious=false;
    clearResult();
    text("outPrompt","正在准备模型");
    ui.state.running=true;
    ui.state.status="starting";enable();
    if(ui.batchRun){ui.fedRun=r.run_id;ui.localFeed=r.run_id;void feedBatch(r.run_id);}
    await poll(true);
    schedulePoll();
  }
  async function stop() {
    ui.localFeed="";
    $("stopBtn").disabled=true;
    try {await post("stop",{run_id:ui.ownRun || ui.state?.run_id}); await poll(true);}
    catch(e){if(!ui.expired)notify(e.message);}
    finally {enable();}
  }

  /* 原图和输出在同一轮解码后成对更新。整图分类只叠加文字，不生成任何框。 */
  function paint(canvas,img,row) {
    const ctx=canvas.getContext("2d");
    canvas.width=img.naturalWidth;canvas.height=img.naturalHeight;
    ctx.drawImage(img,0,0);
    const size=Math.max(14,Math.round(Math.min(canvas.width,canvas.height)/28));
    ctx.font="600 "+size+"px 'Microsoft YaHei UI',sans-serif";
    ctx.textBaseline="top";
    function badge(s,x,y,background) {
      const w=Math.min(canvas.width,Math.ceil(ctx.measureText(s).width)+18);
      x=Math.max(0,Math.min(x,canvas.width-w));y=Math.max(0,Math.min(y,canvas.height-size-15));
      ctx.fillStyle=background;ctx.fillRect(x,y,w,size+14);
      ctx.fillStyle="#fff";ctx.fillText(s,x+9,y+6,Math.max(1,w-18));
    }
    if(row.kind==="classification") {
      badge(prettyName(row.class_name)+"   "+pct(row.confidence),12,12,"rgba(8,32,47,.90)");
    } else {
      const sx=canvas.width/row.width, sy=canvas.height/row.height;
      row.boxes.forEach((b,i)=>{
        const [x1,y1,x2,y2]=b.xyxy;
        ctx.lineWidth=Math.max(2,size*.14);
        ctx.strokeStyle=["#24f5c5","#ffd060","#89bcff"][i%3];
        ctx.strokeRect(x1*sx,y1*sy,(x2-x1)*sx,(y2-y1)*sy);
        badge(b.label+" "+pct(b.score),x1*sx,Math.max(0,y1*sy-size-14),"rgba(12,42,58,.94)");
      });
      if(!row.boxes.length) badge("未检出目标",12,12,"rgba(8,32,47,.90)");
    }
  }
  async function renderPair(s) {
    const row=s.last;
    if(!row||!s.preview||ui.renderedFrame===row.id) return;
    const current=++ui.previewEpoch, img=new Image();img.src=toJpg(s.preview);
    await img.decode();
    if(current!==ui.previewEpoch || ui.suppressPrevious) return;
    ui.renderedFrame=row.id;
    showRaw(img.src,row.width,row.height);
    paint($("output"),img,row);
    $("output").hidden=false; $("outEmpty").hidden=true;
    document.querySelector('[data-zoom="out"]').disabled=false;
    if(row.source==="image_batch" && row.run===ui.batchRun && ui.batch[row.frame-1]){
      text("fileName",row.frame+"/"+ui.batch.length+" · "+ui.batch[row.frame-1].name);
    }
    text("frameNo","帧 "+row.frame);$("frameNo").hidden=false;
    const det=row.kind==="detection";
    text("outType",det?"目标检测 · "+row.box_count+" 个":"整图分类");
    text("kindTitle",det?"最高分目标":"预测类别");
    text("classification",prettyName(row.class_name));$("classification").title=row.class_name;
    $("flagged").hidden=!row.review;$("flagged").title=row.review;
    text("confidence",pct(row.confidence));
    text("preTime",ms(row.preprocess_ms));text("modelTime",ms(row.model_ms));text("postTime",ms(row.postprocess_ms));
    text("latency",fixed(row.e2e_ms,2));
    const context=row.source.startsWith("demo_")?"公开示例，仅验证流程。":"";
    const why=row.review?"复核原因为"+row.review+"。":"";
    // init_ms 仅记录当前任务创建后端的时间。V21 的位流加载在独占维护窗口内更早完成。
    const setup=validNum(s.init_ms)?" 本次任务初始化 "+ms(s.init_ms)+"，单帧耗时另计。":"";
    text("interpretation",row.backend+" · "+context+why+(det?"框为模型返回的原图坐标。":"整图分类，不提供缺陷位置。")+setup);
  }
  function updateTotals(s) {
    text("processed",s.processed);text("reviewed",s.review_count);text("saved","已留样 "+s.saved_count+" 张");
    // 单张没有帧间隔，只显示耗时倒数，并明确区分视频实测吞吐。
    const still=s.last && ["demo_image","image","upload_image","file_image"].includes(s.last.source) && s.last.e2e_ms>0;
    text("fpsTitle",still?"单图折算帧率":"实时帧率");
    text("fps",fixed(still ? 1000/s.last.e2e_ms : s.fps,2));
    text("fpsNote",still?"按单图耗时折算，非视频实测":"最近 30 帧输出间隔");
    text("objectCount",s.last?.kind==="detection"?"共 "+s.object_count+" 个目标":"当前任务");
    const list=Object.entries(s.counts).sort((a,b)=>b[1]-a[1]);
    const host=$("classes");host.replaceChildren();
    for(const [name,n] of list){
      const chip=document.createElement("span");chip.textContent=prettyName(name)+" × "+n;host.append(chip);
    }
    $("totals").hidden=!list.length;
  }
  function updateHistory(s, force=false) {
    const key=[s.history_count,s.history?.[0]?.id,$("filter").checked].join("/");
    if(key===ui.renderedLog && !force) return;
    ui.renderedLog=key;
    text("recordCount",s.history_count+" 条");
    const filtered=$("filter").checked;
    const rows=s.history.filter(r=>!filtered||r.review),host=$("history");host.replaceChildren();
    text("historyLimit","最近 "+s.history.length+" 条 · 全部 CSV 共 "+s.history_count+" 条");
    $("historyEmpty").hidden=!!rows.length;
    text("historyEmpty",filtered?"最近记录中没有待复核帧":"暂无记录，运行后将在此显示");
    for(const r of rows) {
      const tr=document.createElement("tr");
      function add(v,cls="") {const td=document.createElement("td");td.className=cls;td.textContent=v;td.title=v;tr.append(td);return td;}
      const date=new Date(r.utc);
      add(date.toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false})).title = "设备原始记录（UTC） "+r.utc;
      add((s.sources[r.source]||r.source)+" · "+r.frame,"muted");
      if(r.source==="image_batch" && r.run===ui.batchRun && ui.batch[r.frame-1])tr.lastChild.title=ui.batch[r.frame-1].name;
      add(short[r.model]||r.model);add(prettyName(r.class_name));add(pct(r.confidence));add(ms(r.e2e_ms));
      add(r.review||"—",r.review?"alert":"muted");
      if(r.file) {
        const td=add(""),btn=document.createElement("button");
        btn.textContent="下载";btn.type="button";btn.className="subtle";
        btn.addEventListener("click",()=>download("evidence/"+r.file,r.file));td.append(btn);
      } else add("未留样","muted");
      host.append(tr);
    }
  }

  // 只给本会话自己提交的多图任务附上本机名称。文件名不发到板卡，CSV 不包含完整路径。
  // 每列统一加引号，双引号写两次。防止公式和隐藏控制字符在电子表格中触发解释。
  function csvCell(value) {
    let s=String(value??"").replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g," ");
    if(/^[\s\u200b-\u200f\ufeff]*[=+\-@＝＋－＠]/u.test(s))s="'"+s;
    return '"'+s.replace(/"/g,'""')+'"';
  }
  async function exportBatch() {
    if(ui.exportLock || !ui.batchRun || !$("batchCsv") || $("batchCsv").disabled) return;
    const run=ui.batchRun, files=ui.batch.map(file=>file.name);
    ui.exportLock=true;enable();notify("");
    try {
      const data=await api("batch",{headers:{"X-Run-Id":run}});
      if(ui.batchRun!==run || data.run_id!==run || !Array.isArray(data.rows) ||
         data.rows.length!==files.length || !Array.isArray(data.header)) throw new Error("批次已变，请核对任务和图片。");
      const frame=data.header.indexOf("帧序号"), id=data.header.indexOf("任务ID");
      const table=[["本机文件名",...data.header]];
      data.rows.forEach((row,i)=>{
        if(!Array.isArray(row) || row.length!==data.header.length || row[frame]!==i+1 || row[id]!==run)
          throw new Error("无法一一对应原图，请查看全部历史。");
        table.push([files[i],...row]);
      });
      const csv="\uFEFF"+table.map(row=>row.map(csvCell).join(",")).join("\r\n")+"\r\n";
      const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
      const a=document.createElement("a");a.href=url;a.download="KVI-batch-"+run.slice(0,12)+".csv";
      document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    } catch(e) {if(!ui.expired)notify(e.message);}
    finally {ui.exportLock=false;enable();}
  }

  async function download(path,name) {
    if(ui.exportLock)return;
    ui.exportLock=true;enable();notify("");
    try {
      const blob=await api(path,{},true),url=URL.createObjectURL(blob),a=document.createElement("a");
      a.href=url;a.download=name;document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    } catch(e) {if(!ui.expired)notify(e.message);}
    finally {ui.exportLock=false;enable();}
  }

  async function poll(immediate=false) {
    if(ui.expired||ui.fetchLock||(!immediate&&ui.busy))return;
    ui.fetchLock=true;
    const epoch=ui.sourceEpoch;
    try {
      const s=await api("latest",{headers:{"X-Frame-Id":ui.renderedFrame}});
      if(epoch!==ui.sourceEpoch || (ui.ownRun && ui.activeRun && s.run_id!==ui.activeRun && ui.busy)) return;
      ui.state=s; connection(true);fillOptions(s);
      updateHistory(s);
      $("diskWarning").hidden=!s.warning;text("diskWarning",s.warning);
      if(ui.initial) {
        ui.initial=false;
        if(!s.run_id) {
          await choose("image");enable();return;
        }
      }
      if(s.run_id && (s.running || !ui.suppressPrevious)) {
        if(ui.activeRun!==s.run_id) {
          ui.activeRun=s.run_id;ui.suppressPrevious=false;clearResult();
          ui.source=s.settings.source;
          ui.mode=ui.source==="camera"?"camera":ui.source.includes("video")?"video":"image";
          ui.selectedName=ui.source==="upload_image"?"本次上传图片":ui.source==="browser_video"?"本地视频，请重新选择":"";
          $("models").value=s.settings.model_id;
          $("threshold").value=Math.round(s.settings.min_confidence*100);
          $("saveMode").value=s.settings.save_mode;$("focus").value=s.settings.review_classes.join(",");
          if(ui.source==="image_batch"){ui.batch=[];ui.batchRun="";ui.selectedName="多图抽检 · 如需复测请重新选择";}
          ui.inputReady=ui.source!=="image_batch" && (ui.source!=="browser_video" || !!ui.localUrl);
          chooserUI();
        }
        text("status",statuses[s.status]||"检查中");$("status").dataset.mode=s.status;
        text("message",s.running && s.settings.source==="image_batch" ? s.message+" · "+s.processed+"/"+s.settings.max_frames:s.message);
        if(s.status==="error") notify(s.message);
        if(s.status==="running" && s.settings.source==="browser_video" && ui.fedRun!==s.run_id && !ui.localFeed && ui.ownRun===s.run_id && ui.localUrl){
          ui.fedRun=s.run_id;ui.localFeed=s.run_id;void feed(s.run_id);
        }
        if(!s.running){ui.localFeed="";ui.ownRun="";}
        if(s.running&&!s.last)text("outPrompt",s.status==="starting"?"正在加载模型":"正在处理首帧");
        updateTotals(s);
        await renderPair(s);
        if(s.status==="done" && s.run_id===ui.batchRun && s.settings.source==="image_batch" && ui.batchStart) {
          if(!ui.batchElapsed)ui.batchElapsed=((performance.now()-ui.batchStart)/1000).toFixed(2);
          text("message",s.message+" · 从启动到显示 "+ui.batchElapsed+" 秒 · 可导出本批");
        }
      }
      enable();
    } catch(e) {if(!ui.expired){connection(false);notify(e.message);}}
    finally {ui.fetchLock=false;}
  }
  // 空闲时 2 秒轮询一次。点击开始就重新排下一次刷新，避免首图等到旧的空闲定时器。
  // 由同一个计时器串行安排，fetchLock 限制在途请求。只读状态，不会重复提交图像。
  let timer=0, firstRefresh=-Infinity;
  function schedulePoll() {
    clearTimeout(timer);
    if(ui.expired) return;
    const delayMs=performance.now()-firstRefresh<2000 ? 120 : 225;
    timer=setTimeout(heartbeat,ui.state?.running ? delayMs : 2000);
  }
  async function heartbeat() {
    await poll();
    schedulePoll();
  }
  function move(toHistory) {
    $(toHistory?"records":"workspace").scrollIntoView({block:"start",behavior:"smooth"});
    $("historyTab").classList.toggle("active",toHistory);$("liveTab").classList.toggle("active",!toHistory);
  }
  on("liveTab","click",()=>move(false));on("historyTab","click",()=>move(true));
  document.querySelectorAll("[data-source]").forEach(b=>b.addEventListener("click",()=>guarded(()=>choose(b.dataset.source))));
  on("pick","click",()=>$(ui.mode==="image"?"pickImage":"pickVideo").click());
  on("pickImage","change",e=>guarded(()=>pickFile(e.target,false)));on("pickVideo","change",e=>guarded(()=>pickFile(e.target,true)));
  on("useDemo","click",()=>guarded(()=>choose(ui.mode)));
  on("models","change",()=>{
    modelInfo();enable();
    if($("models").value==="yolo8lab") text("message",ui.source.startsWith("demo_") ? "公开示例 · 仅用于本机研究，不用于产线判定。" : "请点击图片或视频，切换到内置公开示例。");
    else if(!ui.state?.running) text("message","已选择推理模型，按开始运行。");
  });on("threshold","input",ruleSummary);on("focus","input",ruleSummary);
  on("rescan","click",()=>guarded(async()=>{
    const fresh=await post("rescan");fillOptions(fresh,true);
    if(ui.source==="camera")ui.inputReady=!!$("cameraList").value;
    text("message","已读取 "+Object.keys(fresh.models).length+" 个模型，"+fresh.devices.length+" 台 USB 相机");
  }));
  on("cameraList","change",()=>{ui.inputReady=!!$("cameraList").value;enable();});
  on("start","click",()=>guarded(start));on("stopBtn","click",stop);
  on("filter","change",()=>{if(ui.state)updateHistory(ui.state,true);});
  on("batchCsv","click",exportBatch);
  on("csv","click",()=>download("export.csv","KVI-events.csv"));
  on("zip","click",()=>download("evidence.zip","KVI-evidence.zip"));
  document.querySelectorAll("[data-zoom]").forEach(b=>b.addEventListener("click",()=>{
    const raw=b.dataset.zoom==="raw";$("zoomImage").src=raw?$("raw").src:$("output").toDataURL("image/png");
    text("zoomTitle",raw?"原始图像预览":"检测结果");
    text("zoomNote",raw?$("dimensions").textContent:$("classification").textContent+" · "+$("confidence").textContent);
    $("enlarge").showModal();
  }));
  on("closeZoom","click",()=>$("enlarge").close());
  window.addEventListener("pagehide",()=>{
    if(ui.ownRun && token) {
      fetch("/api/stop",{method:"POST",credentials:"omit",redirect:"error",keepalive:true,
        headers:{"Content-Type":"application/json",Authorization:"token "+token},body:JSON.stringify({run_id:ui.ownRun})}).catch(()=>{});
    }
  });
  // SSH 只转发字节。比较 HTTP Date 与浏览器时间，不从旧记录推算当前偏差。
  // 仅提示，不改系统日历、历史记录和推理的单调计时。
  function showClockStatus(header) {
    const remote = Date.parse(header || ""), note = $("clockNote");
    const ok = Number.isFinite(remote);
    if(ok && Math.abs(Date.now()-remote)<=120000) { note.hidden=true; return; }
    const label = ok ? "板端与电脑时钟相差超过 2 分钟。板端日期为 "+
      new Date(remote).toLocaleDateString("zh-CN")+"（按电脑时区显示）。" : "无法核对板端时间。";
    const prompt=label+"请按任务号和帧号核对记录。耗时计量不受此影响。";
    if(note.textContent!==prompt)note.textContent=prompt;
    note.hidden=false;
  }
  if(!token)failAuth();else void heartbeat();
})();
