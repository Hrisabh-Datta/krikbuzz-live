'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num = v => Number(v ?? 0);
const fmt = v => num(v).toFixed(2);
const url = '/api/matches/demo';
const storeKey = 'krikbuzz-score-v1';
let cache = null;
try { cache = JSON.parse(localStorage.getItem(storeKey)); } catch {}
let model = {seq: cache?.seq || 0, score: cache?.score || null, balls: cache?.balls || [], summary: cache?.summary || null, mode: cache?.mode || 'local', leaderboard: [], messages: [], predictions: []};
let token = sessionStorage.getItem('krikbuzz-token') || '';
let user = null, selectedBucket = null, selectionKey = '', authMode = 'login', filter = 'all', shown = 25, socket = null, reconnectTimer, backoff = 400, booted = false, toastTimer, asking = false, pendingPrediction = false, postingChat = false;
let notifications = false;

async function api(path, options = {}) {
  const headers = {'Content-Type':'application/json', ...(token ? {'Authorization':'Bearer ' + token} : {}), ...(options.headers || {})};
  const response = await fetch(path, {...options, headers, cache:'no-store'});
  let result;
  try { result = await response.json(); } catch { throw new Error('The match server is unavailable. Please retry.'); }
  if (!response.ok) {
    let detail = result.detail || 'Request failed. Please try again.';
    if (Array.isArray(detail)) detail = detail.map(x => x.msg).join('; ');
    const error = new Error(detail); error.status = response.status; throw error;
  }
  return result;
}
function save() {
  try { localStorage.setItem(storeKey, JSON.stringify({seq:model.seq,score:model.score,balls:model.balls.slice(-80),summary:model.summary,mode:model.mode})); } catch {}
}
function connection(state, label) {
  $('connDot').className = 'conn-dot ' + state;
  $('connText').textContent = label;
}
function toast(message) {
  $('toast').textContent = message; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 3500);
}
function ballType(ball) { return ball.wicket ? 'wicket' : ball.outcome === '6' ? 'six' : ball.outcome === '4' ? 'boundary' : !ball.legal ? 'wide' : ''; }
function ballName(ball) { return ball.wicket ? 'Wicket' : ball.outcome === 'WD' ? 'Wide' : ball.outcome === '6' ? 'Six!' : ball.outcome === '4' ? 'Four!' : ball.runs === 0 ? 'Dot ball' : ball.runs + (ball.runs === 1 ? ' run' : ' runs'); }
function ballHtml(ball) { return '<span class="ball ' + ballType(ball) + '" aria-label="' + esc(ballName(ball)) + '">' + esc(ball.outcome === 'WD' ? 'Wd' : ball.outcome) + '</span>'; }
function predKey(s) { return s?.predictionOver ? s.predictionInnings + ':' + s.predictionOver : ''; }
function renderScore() {
  const s = model.score; if (!s) return;
  const names = {IND:'India', AUS:'Australia'}, flags = {IND:'🇮🇳', AUS:'🇦🇺'};
  $('teams').innerHTML = [s.battingTeam,s.bowlingTeam].map((t,i) => '<div class="team-row"><span class="flag" aria-hidden="true">'+flags[t]+'</span><div><div class="team-name">'+esc(names[t])+' <span class="team-code">'+esc(t)+'</span></div><div class="team-detail">'+(i===0 ? 'Batting · Innings ' + esc(s.inningsNumber) : 'Bowling')+'</div></div>'+(i===0?'<span class="batting-status">BAT</span>':'')+'</div>').join('');
  $('scoreLabel').textContent = s.battingTeam + ' SCORE';
  $('score').textContent = s.runs + '/' + s.wickets;
  $('scoreMeta').textContent = s.overs + ' / ' + s.maxOvers + ' overs';
  $('runRate').textContent = fmt(s.runRate);
  $('legalBalls').textContent = s.legalBalls + '/' + s.maxOvers*6;
  if (s.ended) {
    if (s.target !== null) {
      $('situation').textContent = s.runs >= s.target ? names[s.battingTeam] + ' win by ' + (10-s.wickets) + ' wickets. New demo match shortly.' : s.runs === s.target-1 ? 'Match tied. New demo match shortly.' : names[s.bowlingTeam] + ' win by ' + (s.target-1-s.runs) + ' runs. New demo match shortly.';
    } else $('situation').textContent = 'Innings complete · ' + names[s.bowlingTeam] + ' need ' + (s.runs+1) + ' to win.';
  } else if (s.target !== null) {
    $('situation').textContent = names[s.battingTeam] + ' need ' + Math.max(0,s.target-s.runs) + ' runs from ' + (s.maxOvers*6-s.legalBalls) + ' balls';
  } else $('situation').textContent = 'India vs Australia · Match ' + s.cycle + ' · First innings';
  renderBatters();
  renderOver();
  renderPrediction();
}
function batterTable(full) {
  const s = model.score; if (!s) return '';
  let names = full ? Object.keys(s.batters) : [...new Set([s.striker,s.nonStriker])];
  if (!full && s.ended) names = Object.keys(s.batters).slice(-2);
  return names.map(name => { const b=s.batters[name]; if(!b)return ''; return '<tr><td class="batter-name">'+esc(name)+(s.striker===name&&!s.ended?' <span class="strike-star" aria-label="on strike">*</span>':'')+(b.out?'<span class="out-state">out</span>':'')+'</td><td><strong>'+b.runs+'</strong></td><td>'+b.balls+'</td><td>'+b.fours+'</td><td>'+b.sixes+'</td><td>'+(b.balls ? (b.runs*100/b.balls).toFixed(1) : '0.0')+'</td></tr>'; }).join('');
}
function renderBatters() {
  $('batterRows').innerHTML = batterTable(false);
  if ($('scoreDialog').open) renderFullScore();
}
function renderFullScore() {
  const s = model.score;
  $('fullScore').innerHTML = s ? '<p class="help">' + esc(s.battingTeam) + ' · ' + s.runs + '/' + s.wickets + ' · ' + esc(s.overs) + ' overs</p><table><thead><tr><th>Batter</th><th>R</th><th>B</th><th>4s</th><th>6s</th><th>SR</th></tr></thead><tbody>'+batterTable(true)+'</tbody></table>' : '<p class="empty">Scorecard not yet available.</p>';
}
function renderOver() {
  const s=model.score; if(!s) return;
  const last = [...model.balls].reverse().find(b => b.innings === s.innings);
  const over = last?.over || s.currentOver;
  const deliveries = model.balls.filter(b=>b.innings===s.innings&&b.over===over);
  $('overLabel').textContent='Over '+over+(last?.overComplete?' · complete':'');
  $('overBalls').innerHTML=deliveries.map(ballHtml).join('')+Array.from({length:Math.max(0,6-deliveries.filter(b=>b.legal).length)},()=>'<span class="empty-ball" aria-hidden="true">–</span>').join('');
  $('overTotal').textContent=deliveries.reduce((tot,b)=>tot+b.runs,0);
}
function renderFeed() {
  const balls=[...model.balls].reverse().filter(b=>filter==='all'||b.wicket||b.outcome==='4'||b.outcome==='6');
  if (!balls.length) { $('feed').innerHTML='<div class="empty">'+(filter==='all'?'Waiting for the first delivery…':'No highlights yet. Keep watching!')+'</div>'; }
  else {
    let prior;
    $('feed').innerHTML=balls.slice(0,shown).map(b=>{
      let divider = prior !== b.innings ? '<div class="feed-divider">'+esc(b.scoreboard.battingTeam)+' · Innings '+esc(b.scoreboard.inningsNumber)+' · Match '+esc(b.scoreboard.cycle)+'</div>' : '';
      prior=b.innings;
      return divider+'<article class="feed-item"><span class="feed-time">'+(b.over-1)+'.'+b.ball+(!b.legal?'w':'')+'</span>'+ballHtml(b)+'<div class="feed-copy"><strong>'+esc(ballName(b))+' <span class="feed-score-inline">· '+esc(b.batter)+'</span></strong><p>'+esc(b.commentary||'Commentary is being prepared…')+'</p><span class="feed-score">'+esc(b.scoreboard.battingTeam)+' '+b.scoreboard.runs+'/'+b.scoreboard.wickets+' · '+esc(b.scoreboard.overs)+' ov</span></div></article>';
    }).join('');
  }
  $('loadMore').hidden = balls.length<=shown;
}
function renderPrediction() {
  const s=model.score, key=predKey(s);
  if(key!==selectionKey){selectionKey=key; selectedBucket=null;$('predictionStatus').textContent='';}
  const prediction=model.predictions.find(p=>p.innings===s?.predictionInnings&&p.over===s?.predictionOver);
  const open=Boolean(key);
  $('predTag').textContent=prediction?'ENTERED':open?'OPEN':'CLOSED';
  $('predTag').classList.toggle('locked',!!prediction||!open);
  $('predictionLabel').textContent=open?'Over '+s.predictionOver+' · Innings '+((s.predictionInnings-1)%2+1):'Innings ending';
  document.querySelectorAll('.bucket').forEach(b=>{
    const active=b.dataset.bucket===(prediction?.bucket||selectedBucket);
    b.classList.toggle('selected',active); b.setAttribute('aria-pressed',String(active));
    b.disabled=!open||!!prediction||pendingPrediction;
  });
  $('predictBtn').textContent=pendingPrediction?'Submitting…':prediction?'Prediction submitted':!open?'Next innings soon':user?'Lock my prediction':'Sign in to predict';
  $('predictBtn').disabled=pendingPrediction||!open||!!prediction|| (!!user&&!selectedBucket);
  const latest=model.predictions.find(p=>p.status==='scored'||p.status==='void');
  $('predictionHelp').textContent=latest?(latest.status==='void'?'Previous prediction void: incomplete over.':'Last scored prediction: +'+latest.points+' pts · Actual '+latest.actual):'10 points for exact · 3 for adjacent bucket';
}
function renderLeaderboard() {
  $('leaderboard').innerHTML=model.leaderboard.length?model.leaderboard.slice(0,8).map(r=>'<div class="leader-row"><span class="rank">'+r.rank+'</span><span class="avatar" aria-hidden="true">'+esc(r.name.slice(0,1).toUpperCase())+'</span><span class="leader-name">'+esc(r.name)+(r.userId===user?.id?' (you)':'')+'</span><strong class="leader-points">'+r.points+'</strong></div>').join(''):'<div class="empty">Be the first to make a prediction.</div>';
}
function renderChat() {
  const list=$('chatList'), nearBottom=list.scrollHeight-list.scrollTop-list.clientHeight<70;
  list.innerHTML=model.messages.length?model.messages.map(m=>'<div class="chat-row"><span class="avatar" aria-hidden="true">'+esc(m.name.slice(0,1).toUpperCase())+'</span><div><div class="chat-meta"><strong>'+esc(m.name)+(m.userId===user?.id?' (you)':'')+'</strong><span>'+new Date(m.timestamp*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})+'</span></div><p>'+esc(m.text)+'</p></div></div>').join(''):'<div class="empty">No messages yet. Start the conversation.</div>';
  if(nearBottom)list.scrollTop=list.scrollHeight;
}
function renderSummary() {
  $('summaryCard').hidden=!model.summary;
  if(model.summary) $('summaryList').innerHTML=model.summary.highlights.map(x=>'<li>'+esc(x)+'</li>').join('');
}
function renderAuth() {
  $('authBtn').textContent=user?'Sign out · '+user.name.split(' ')[0]:'Sign in';
  $('authBtn').title=user?'Sign out':'Sign in';
  renderPrediction(); renderLeaderboard(); renderChat();
}
function renderAll(){renderScore();renderFeed();renderLeaderboard();renderChat();renderSummary();$('aiMode').textContent=model.mode==='llm'?'LLM ENABLED':'DATA MODE';}
function mergeChat(messages) {
  const map=new Map(model.messages.map(m=>[m.id,m])); messages.forEach(m=>map.set(m.id,m));
  model.messages=[...map.values()].sort((a,b)=>a.id-b.id).slice(-100); renderChat();
}
async function refreshAncillary(){
  const tasks=[api(url+'/leaderboard').then(r=>{model.leaderboard=r.leaderboard;renderLeaderboard();}),api(url+'/chat').then(r=>mergeChat(r.messages))];
  if(user)tasks.push(refreshPredictions());
  await Promise.allSettled(tasks);
}
async function refreshPredictions() { if(!user)return; try {const r=await api(url+'/predictions');model.predictions=r.predictions;renderPrediction();}catch(e){if(e.status===401)clearAuth();} }
function receive(data) {
  if(data.type==='ball'){
    if(data.seq<=model.seq)return;
    if(data.seq!==model.seq+1){connection('','Recovering missed balls…');socket?.close();return;}
    model.seq=data.seq;model.score=data.scoreboard;model.balls.push(data);model.balls=model.balls.slice(-250);save();
    renderScore();renderFeed();
    if(data.overComplete||data.scoreboard.ended)refreshPredictions();
    if(data.wicket&&notifications && 'Notification' in window && Notification.permission==='granted' && Date.now()/1000-data.timestamp<6){
      navigator.serviceWorker?.ready.then(reg=>reg.showNotification('Wicket! '+data.batter+' is out',{body:data.scoreboard.battingTeam+' '+data.scoreboard.runs+'/'+data.scoreboard.wickets,tag:'wicket-'+data.seq,icon:'/assets/icon.png'})).catch(()=>{});
    }
  }
  else if(data.type==='commentary'){
    const b=model.balls.find(b=>b.seq===data.seq);if(b){b.commentary=data.commentary;b.commentaryMode=data.commentaryMode;renderFeed();save();}
  }
  else if(data.type==='leaderboard'){model.leaderboard=data.leaderboard;renderLeaderboard();refreshPredictions();}
  else if(data.type==='chat')mergeChat([data.message]);
  else if(data.type==='summary'){if(!model.summary||data.innings>=model.summary.innings){model.summary=data;renderSummary();save();}}
}
function connect() {
  if(!booted||!navigator.onLine||socket?.readyState===WebSocket.OPEN||socket?.readyState===WebSocket.CONNECTING)return;
  connection('','Connecting…');
  const proto=location.protocol==='https:'?'wss:':'ws:';
  const ws=new WebSocket(proto+'//'+location.host+'/ws?matchId=demo&since='+model.seq);
  socket=ws;
  ws.onopen=()=>{if(socket!==ws)return;backoff=400;connection('online','Live · connected');refreshAncillary();};
  ws.onmessage=e=>{if(socket!==ws)return;try{receive(JSON.parse(e.data));}catch(err){console.error(err);ws.close();}};
  ws.onclose=e=>{if(socket!==ws)return;socket=null;connection('offline',navigator.onLine?'Reconnecting…':'Offline · saved score');
    clearTimeout(reconnectTimer);
    if(e.code===1008){booted=false;setTimeout(boot,1000);return;}
    if(navigator.onLine){reconnectTimer=setTimeout(connect,backoff+Math.random()*250);backoff=Math.min(backoff*2,8000);}
  };
  ws.onerror=()=>ws.close();
}
async function boot() {
  if(booted)return;
  if(model.score){renderAll();connection('offline','Saved score');}
  try{
    const snapshot=await api(url);
    if(!model.score||snapshot.seq<model.seq){model.seq=snapshot.seq;model.score=snapshot.scoreboard;model.balls=snapshot.recentBalls||[];}
    // If cached, keep its exact sequence and recover through WebSocket; do not jump ahead.
    // Merge current commentary for already-received balls.
    if(model.score){const recent=new Map((snapshot.recentBalls||[]).map(b=>[b.seq,b]));model.balls=model.balls.map(b=>recent.get(b.seq)||b);}
    model.summary=snapshot.summary||model.summary;model.mode=snapshot.aiMode;booted=true;save();renderAll();connect();
  }catch(e){connection('offline',model.score?'Offline · saved score':'Server unavailable');if(!model.score)$('situation').textContent='Waiting for the match server. Retrying automatically…';clearTimeout(reconnectTimer);reconnectTimer=setTimeout(boot,3000);}
}
function openAuth(mode='login'){setAuthMode(mode);$('authDialog').showModal();$('email').focus();}
function setAuthMode(mode){
  authMode=mode;$('loginTab').classList.toggle('selected',mode==='login');$('signupTab').classList.toggle('selected',mode==='signup');
  $('authTitle').textContent=mode==='login'?'Welcome back':'Join the match';$('authSubtitle').textContent=mode==='login'?'Sign in to predict and chat with fans.':'Create your fan account and start collecting points.';
  $('nameField').hidden=mode!=='signup';$('name').required=mode==='signup';$('password').minLength=mode==='signup'?8:1;$('password').autocomplete=mode==='signup'?'new-password':'current-password';$('authSubmit').textContent=mode==='login'?'Sign in':'Create account';$('authError').textContent='';
}
function clearAuth(){token='';user=null;sessionStorage.removeItem('krikbuzz-token');model.predictions=[];renderAuth();}
$('authBtn').onclick=async()=>{if(!user){openAuth();return;}try{await api('/api/auth/logout',{method:'POST'});}catch{}clearAuth();toast('Signed out');};
$('closeAuth').onclick=()=>$('authDialog').close();
$('loginTab').onclick=()=>setAuthMode('login');$('signupTab').onclick=()=>setAuthMode('signup');
$('authForm').onsubmit=async e=>{
  e.preventDefault();const btn=$('authSubmit');btn.disabled=true;$('authError').textContent='';
  try{
    const payload={email:$('email').value,password:$('password').value};if(authMode==='signup')payload.name=$('name').value;
    const res=await api('/api/auth/'+authMode,{method:'POST',body:JSON.stringify(payload)});
    token=res.token;user=res.user;sessionStorage.setItem('krikbuzz-token',token);$('authDialog').close();$('password').value='';renderAuth();refreshPredictions();toast('Welcome, '+user.name+'!');
  }catch(err){$('authError').textContent=err.message;}finally{btn.disabled=false;}
};
document.querySelectorAll('.bucket').forEach(b=>b.onclick=()=>{selectedBucket=b.dataset.bucket;renderPrediction();});
$('predictBtn').onclick=async()=>{
  if(!user){openAuth();return;}
  if(!selectedBucket||pendingPrediction||!model.score?.predictionOver)return;
  const body={innings:model.score.predictionInnings,over:model.score.predictionOver,bucket:selectedBucket}, key=predKey(model.score);
  pendingPrediction=true;renderPrediction();
  try{
    const res=await api(url+'/predictions',{method:'POST',body:JSON.stringify(body)});
    model.predictions.unshift(res.prediction);$('predictionStatus').className='status-block success';$('predictionStatus').textContent=key===predKey(model.score)?'You’re in! Your prediction is locked.':'Prediction saved for over '+body.over+'.';refreshAncillary();
  }catch(e){$('predictionStatus').className='status-block error';$('predictionStatus').textContent=e.message;if(e.status===401){clearAuth();openAuth();}else refreshPredictions();}
  finally{pendingPrediction=false;renderPrediction();}
};
$('chatForm').onsubmit=async e=>{
  e.preventDefault();if(!user){openAuth();return;}if(postingChat)return;
  const text=$('chatText').value.trim();if(!text)return;
  postingChat=true;$('chatForm').querySelector('button').disabled=true;
  try{const r=await api(url+'/chat',{method:'POST',body:JSON.stringify({text})});mergeChat([r.message]);$('chatText').value='';$('chatStatus').className='help';$('chatStatus').textContent='Message sent.';}
  catch(e){$('chatStatus').className='help error';$('chatStatus').textContent=e.message;if(e.status===401){clearAuth();openAuth();}}
  finally{postingChat=false;$('chatForm').querySelector('button').disabled=false;}
};
async function ask(question){
  if(!question.trim()||asking)return;asking=true;$('askAnswer').textContent='Checking recorded match data…';$('askForm').querySelector('.send-btn').disabled=true;
  try{const r=await api(url+'/ask',{method:'POST',body:JSON.stringify({question})});$('askAnswer').textContent=r.answer+' (as of ball #'+r.asOfSeq+')';}
  catch(e){$('askAnswer').textContent=e.message;}
  finally{asking=false;$('askForm').querySelector('.send-btn').disabled=false;}
}
$('askForm').onsubmit=e=>{e.preventDefault();ask($('question').value);};
document.querySelectorAll('.prompt').forEach(b=>b.onclick=()=>{$('question').value=b.dataset.question;ask(b.dataset.question);});
const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition;
if(!SpeechRecognition)$('micBtn').hidden=true;
else $('micBtn').onclick=()=>{try{const recognition=new SpeechRecognition();recognition.lang='en-IN';recognition.onstart=()=>{$('askAnswer').textContent='Listening…';};recognition.onresult=e=>{$('question').value=e.results[0][0].transcript;ask($('question').value);};recognition.onerror=()=>{$('askAnswer').textContent='Voice input unavailable. Type your question instead.';};recognition.start();}catch{toast('Voice input unavailable.');}};
$('notifyBtn').onclick=async()=>{
  if(!('Notification' in window)||!('serviceWorker' in navigator)){toast('Notifications require a supported browser and HTTPS.');return;}
  if(notifications){notifications=false;$('notifyBtn').setAttribute('aria-label','Enable wicket notifications');toast('Wicket alerts disabled');return;}
  try{const permission=await Notification.requestPermission();notifications=permission==='granted';$('notifyBtn').setAttribute('aria-label',notifications?'Disable wicket notifications':'Enable wicket notifications');toast(notifications?'Wicket alerts enabled while the match is open.':'Notifications were not enabled.');}catch{toast('Notification permission unavailable.');}
};
document.querySelectorAll('.filter').forEach(b=>b.onclick=()=>{filter=b.dataset.filter;shown=25;document.querySelectorAll('.filter').forEach(x=>{x.classList.toggle('selected',x===b);x.setAttribute('aria-pressed',String(x===b));});renderFeed();});
$('loadMore').onclick=()=>{shown+=25;renderFeed();};
$('showFullScore').onclick=()=>{renderFullScore();$('scoreDialog').showModal();};$('closeScore').onclick=()=>$('scoreDialog').close();
window.addEventListener('online',()=>{if(booted)connect();else boot();});
window.addEventListener('offline',()=>{connection('offline','Offline · saved score');socket?.close();});
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});
if(token)api('/api/auth/me').then(r=>{user=r.user;renderAuth();refreshPredictions();}).catch(e=>{if(e.status===401)clearAuth();});
boot();
