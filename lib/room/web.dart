const roomWeb = r'''<!doctype html>
<html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>SwingCapture · 练习场</title>
<style>
*{box-sizing:border-box}body{margin:auto;max-width:1280px;background:#0e161b;color:#edf4f1;font:17px -apple-system,sans-serif;padding:24px}h1{font-size:24px;margin:0}h2{font-size:21px}header,nav,.row{display:flex;align-items:center;gap:9px;flex-wrap:wrap}header{justify-content:space-between}nav{margin:18px 0}button,input,select{font:inherit;border:1px solid #3d535a;color:inherit;background:#1a2a32;border-radius:12px;padding:12px;min-height:48px;max-width:100%}button{cursor:pointer}button:active,.active{background:#33575d}button:disabled{opacity:.45}.primary{background:#9cedb5;color:#052a24;font-weight:700;border:none;padding-inline:24px}small,#status{color:#aec6c9}#notice{color:#ffd593;min-height:28px}main{display:grid;grid-template-columns:230px 1fr;gap:20px}aside button{display:block;width:100%;text-align:left;margin-bottom:7px;overflow-wrap:anywhere}article{background:#15242b;border-radius:20px;padding:16px;min-width:0}section{border-top:1px solid #344750;padding:14px 0}section .row{margin-top:10px}#screen{display:flex;background:black;justify-content:center;border-radius:16px;overflow:hidden}video{min-width:0;flex:1;max-width:46vh;height:54vh;object-fit:contain}#login{margin:15vh auto;max-width:400px}#login input{width:100%;margin:16px 0}#match{color:#ffe0a3}dialog{width:min(430px,90vw);background:#182830;border:1px solid #62848c;border-radius:18px;color:white}dialog::backdrop{background:#0009} [hidden]{display:none!important}@media(max-width:720px){body{padding:12px}main{display:block}aside{display:flex;overflow:auto;gap:8px}aside button{min-width:144px}video{height:42vh}}
</style>
<header><h1>SwingCapture　练习场</h1><span id="status"></span></header>
<form id="login"><h2>连接主控手机</h2>打开手机的「多机位」，输入控制码。<input id="pin" placeholder="8 位控制码" inputmode="numeric" required maxlength="8"><button class="primary">配对</button></form>
<p id="notice" role="status"></p>
<div id="panel" hidden>
<nav><button id="toggle"></button><button id="capture" class="primary">保存这次挥杆</button><button id="add">＋ 新人入场</button></nav>
<main><aside id="groups"></aside><article>
<div id="screen"></div><div class="row" id="transport" hidden><button id="again">重播</button><button id="pause">暂停</button><span id="pass"></span></div>
<div id="list"></div></article></main></div>
<dialog id="dialog"><h2 id="title"></h2><p id="hint"></p><select id="choice"></select><input id="text" maxlength="48" placeholder="姓名"><p class="row"><button id="cancel">取消</button><button id="ok" class="primary">确认</button></p></dialog>
<script>
const $=id=>document.getElementById(id);
let state,selected,signature,playing,round,loop,following=true;
const message=s=>$('notice').textContent=s;
function node(tag,text,parent){const el=document.createElement(tag);el.textContent=text;parent.append(el);return el}
function btn(label,parent,fn){const el=node('button',label,parent);el.onclick=fn;return el}
function name(g){return g.name||'未命名 · '+g.index}
async function api(path,data){
 const res=await fetch(path,data?{method:'POST',headers:{'Content-Type':'application/json','X-Swing':'1'},body:JSON.stringify(data)}:{});
 if(res.status===403){$('panel').hidden=true;$('login').hidden=false;clearInterval(loop);$('screen').replaceChildren();signature=null}
 const result=await res.json();if(!res.ok)throw Error(result.error);return result
}
async function refresh(){
 try{state=await api('/state');$('login').hidden=true;$('panel').hidden=false;
 $('status').textContent=(state.armed?'缓冲中':'已停止')+' · '+(state.cameras.length+1)+' 机位 · 电视'+(state.tv?'在线':'未连接');
 $('toggle').textContent=state.armed?'停止录像':'开始录像';$('capture').disabled=!state.armed;
 const next=JSON.stringify(state);if(next!==signature){signature=next;render()}
 }catch(e){if($('login').hidden)message('连接中断，正在重试')}
}
async function cmd(action,id,value){
 try{await api('/command',{action,id,value});message(action==='capture'?'已请求保存，片段将自动出现':action==='play'?'已加入电视播放队列':'');await refresh()}catch(e){message(e.message)}
}
$('login').onsubmit=async e=>{e.preventDefault();try{await api('/pair',{role:'control',pin:$('pin').value});$('pin').value='';message('');await refresh()}catch(err){message(err.message)}};
$('toggle').onclick=()=>cmd(state.armed?'stop':'start');$('capture').onclick=()=>cmd('capture');$('add').onclick=()=>{following=true;cmd('new')};
function ask(action,id,options,initial){
 $('title').textContent={name:'命名',move:'更正这次挥杆的归属',merge:'确认把本组追加到旧组？'}[action];
 $('hint').textContent=action==='merge'?'保留旧组编号，整组按顺序追加。此操作不能一键撤销。':'';
 $('choice').hidden=action==='name';$('text').hidden=action!=='name';$('text').value=initial||'';
 $('choice').replaceChildren();for(const g of options){const o=node('option',name(g),$('choice'));o.value=g.id;o.selected=g.id===initial}
 $('ok').onclick=()=>{$('dialog').close();if(action==='merge'&&selected===id)selected=$('choice').value;cmd(action,id,action==='name'?$('text').value:$('choice').value)};
 $('cancel').onclick=()=>$('dialog').close();$('dialog').showModal()
}
function render(){
 const side=$('groups'),list=$('list');side.replaceChildren();list.replaceChildren();
 if(following||!state.groups.some(g=>g.id===selected))selected=state.active;
 for(const g of [...state.groups].reverse()){
 const b=btn((g.id===state.active?'● ':'')+name(g)+'　'+state.swings.filter(s=>s.group===g.id).length,side,()=>{selected=g.id;following=selected===state.active;render()});
 if(selected===g.id)b.className='active'}
 const g=state.groups.find(g=>g.id===selected);
 if(!g){node('p','等待击球者入场，也可以手动新建分组。',list);return}
 node('h2',name(g),list);const row=node('div','',list);row.className='row';
 btn('命名',row,()=>ask('name',g.id,[],g.name));
 if(g.id!==state.active)btn('设为当前击球者',row,()=>{following=true;cmd('select',g.id)});
 const older=state.groups.filter(x=>x.index<g.index);
 if(older.length)btn('并入旧组',row,()=>ask('merge',g.id,older,g.suggestion));
 const match=older.find(x=>x.id===g.suggestion);
 if(match){const p=node('p','可能是 '+name(match)+'，目前仍分组保存。 ',list);p.id='match';btn('确认合并…',p,()=>ask('merge',g.id,older,match.id));btn('保持独立',p,()=>cmd('dismiss',g.id))}
 const swings=state.swings.filter(s=>s.group===g.id).sort((a,b)=>b.number-a.number);
 for(const s of swings){
 const block=node('section','',list);node('strong','第 '+s.number+' 次　',block);
 node('small',new Date(s.time).toLocaleString()+'　'+s.views.length+'/'+s.expected.length+' 机位',block);
 const r=node('div','',block);r.className='row';
 if(s.duration>0){btn('本机回放',r,()=>play(s));btn('电视重播',r,()=>cmd('play',s.id))}
 else node('small','等待片段',r);
 if(state.groups.length>1)btn('更正归属',r,()=>ask('move',s.id,state.groups.filter(x=>x.id!==g.id)))}
}
function play(s){
 clearInterval(loop);playing=s;round=1;$('screen').replaceChildren();$('transport').hidden=false;
 const videos=s.views.map(a=>{const v=node('video','',$('screen'));v.playsInline=true;v.muted=true;v.src=a.url;v.playbackRate=.25;v.onerror=()=>message('无法读取片段');v.play().catch(()=>message('请点击继续播放'));return v});
 const seek=()=>videos.forEach((v,i)=>{v.currentTime=s.views[i].offset/1000;v.playbackRate=.25});
 let paused=false,ready=false;
 function resume(){videos.forEach(v=>v.play().catch(()=>message('请允许媒体播放')))}
 $('again').onclick=()=>play(s);$('pause').textContent='暂停';
 $('pause').onclick=()=>{paused=!paused;$('pause').textContent=paused?'继续':'暂停';if(paused)videos.forEach(v=>v.pause());else resume()};
 loop=setInterval(()=>{
 if(paused)return;
 if(!ready){if(!videos.every(v=>v.readyState>=1))return;seek();ready=true;resume();return}
 const t=videos[0].currentTime-s.views[0].offset/1000;
 $('pass').textContent='¼ 倍速　'+round+' / 3';
 if(t>=s.duration/1000-.015||videos.some(v=>v.ended)){
 if(round===3){clearInterval(loop);videos.forEach(v=>v.pause());$('pass').textContent='播放完成';$('pause').disabled=true;return}
 round++;seek();resume();return}
 if(videos.some(v=>v.readyState<2)){videos.forEach(v=>v.pause());return}
 videos.forEach((v,i)=>{const target=t+s.views[i].offset/1000;if(i&&!v.seeking&&Math.abs(v.currentTime-target)>.06)v.currentTime=target;if(v.paused)v.play().catch(()=>{})})
 },80);$('pause').disabled=false;$('screen').scrollIntoView({block:'nearest'})
}
refresh();setInterval(()=>{if($('login').hidden)refresh()},1700)
</script></html>''';
