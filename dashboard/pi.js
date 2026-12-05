(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const parentOrigins = new Set(['http://192.168.75.1:8772',location.protocol+'//'+location.hostname+':18773']);
  const embedded = parent !== window;
  let parentOrigin, visible = !embedded, timer, busy, restartUntil = 0, lastInstance;
  let restartFrom;
  if (embedded) document.documentElement.dataset.embedded = '';

  const serviceLabels = {active:'运行中', activating:'启动中', deactivating:'正在停止',
    inactive:'已停止', failed:'异常', unavailable:'未安装'};
  const show = (id, value) => { $(id).textContent = value ?? '—'; };
  const setState = (id, label, state) => {
    show(id,label);
    $(id).dataset.state = state;
  };
  function duration(seconds) {
    const minutes = Math.floor(seconds / 60);
    const days = Math.floor(minutes / 1440), hours = Math.floor(minutes / 60) % 24;
    return (days ? days + ' 天 ' : '') + (hours ? hours + ' 小时 ' : '') + minutes % 60 + ' 分';
  }
  function render(data) {
    setState('pi-online','在线','online');
    show('pi-cpu',Number.isFinite(data.cpu) ? data.cpu + '%' : '—');
    show('pi-ram',data.ram_used + ' / ' + data.ram_total + ' MiB');
    show('pi-temp',data.temp.toFixed(1) + ' °C');
    show('pi-uptime',duration(data.uptime));
    const {wifi, tailscale, services} = data;
    show('pi-wifi',wifi.connected ? [wifi.ssid || '已连接', Number.isFinite(wifi.dbm) ? wifi.dbm + ' dBm' : ''].filter(Boolean).join(' · ') : '未连接');
    show('pi-lan',wifi.ip);
    setState('pi-tail',tailscale ? '在线' : '未连接',tailscale ? 'online' : 'offline');
    for(const [id,unit] of Object.entries({'pi-magpie':'pi-magpie', 'pi-dashboard':'jz07u-dashboard',
                                         'pi-display':'pi-display', 'pi-mihomo':'pi-mihomo'})) {
      const state = services[unit + '.service'];
      setState(id,serviceLabels[state] || '未知',state || '');
    }
    lastInstance = data.display_instance;
    if (restartUntil && lastInstance !== restartFrom && services['pi-display.service'] === 'active') {
      restartUntil = 0;
      show('pi-result','小屏已重新上线');
    } else if (restartUntil && Date.now() > restartUntil) {
      restartUntil = 0;
      show('pi-result','等待小屏恢复超时，请刷新状态');
    }
    $('pi-restart').disabled = restartUntil > 0 || services['pi-display.service'] !== 'active';
  }
  async function request(path, method = 'GET', payload = undefined) {
    const init = {method,cache:'no-store',signal:AbortSignal.timeout(7000)};
    if (payload !== undefined) {
      init.headers = {'Content-Type':'application/json'};
      init.body = JSON.stringify(payload);
    }
    const response = await fetch(path,init);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '请求未完成');
    return data;
  }
  const carrierLabels={not_configured:'等待首次登录',authorizing:'等待扫码',running:'正在读取官网',
    login_required:'登录已失效，请重新登录',synced:'已校正',unavailable:'读取失败，沿用上次校正值'};
  let carrierWatching=false;
  async function refreshCarrier() {
    try {
      const data=await request('api/carrier');
      carrierWatching=data.status==='authorizing';
      const last=data.last_success && new Date(data.last_success).toLocaleString('zh-CN',{
        timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
      show('pi-carrier-status',[carrierLabels[data.status] || '状态未知',last && '上次 '+last].filter(Boolean).join(' · '));
      const running=carrierWatching || data.status==='running';
      $('pi-carrier-auth').disabled=running;
      $('pi-carrier-refresh').disabled=running;
      if(carrierWatching) $('pi-carrier-qr').src='carrier-qr.png?t='+Date.now();
      else $('pi-carrier-login').hidden=true;
    } catch {
      show('pi-carrier-status','校正状态暂不可读');
    }
  }
  $('pi-carrier-qr').onload=()=>{if(carrierWatching) $('pi-carrier-login').hidden=false;};
  $('pi-carrier-qr').onerror=()=>{ $('pi-carrier-login').hidden=true; };
  async function carrierAction(action) {
    const buttons=[$('pi-carrier-auth'),$('pi-carrier-refresh')];
    buttons.forEach(button=>{button.disabled=true;});
    show('pi-carrier-status','正在打开中国移动…');
    try{
      await request('api/carrier/'+action,'POST');
      setTimeout(refresh,1200);
    } catch(error){
      show('pi-carrier-status',error.message);
      buttons.forEach(button=>{button.disabled=false;});
    }
  }
  $('pi-carrier-auth').onclick=()=>carrierAction('authorize');
  $('pi-carrier-refresh').onclick=()=>carrierAction('refresh');
  let changingFallback = false;
  let renderedFallbackKeys = '';
  function renderFallback(data) {
    const master = $('pi-fallback-enabled');
    master.disabled = !data.configured;
    master.checked = Boolean(data.enabled);
    $('pi-fallback-keys').hidden = !data.configured;
    show('pi-fallback-status', !data.configured ? '待配置' : data.enabled ? '已启用' : '已关闭');
    const keys = data.keys || [];
    const signature = JSON.stringify(keys);
    if (signature === renderedFallbackKeys) return;
    renderedFallbackKeys = signature;
    const rows = keys.map(key => {
      const row = document.createElement('div');
      const name = document.createElement('dt');
      name.textContent = key.name;
      const setting = document.createElement('dd');
      if (key.excluded) {
        setting.textContent = '仅 GPT';
      } else {
        const toggle = document.createElement('input');
        toggle.type = 'checkbox';
        toggle.checked = key.enabled;
        toggle.setAttribute('aria-label', key.name + '的模型保底');
        toggle.onchange = () => changeFallback(key.id, toggle);
        setting.append(toggle);
      }
      row.append(name, setting);
      return row;
    });
    $('pi-fallback-rows').replaceChildren(...rows);
  }
  async function refreshFallback() {
    try {
      const data = await request('api/fallback');
      if (!changingFallback) renderFallback(data);
    } catch {
      show('pi-fallback-status','设置暂不可读');
    }
  }
  async function changeFallback(id, toggle) {
    if (changingFallback) {
      toggle.checked = !toggle.checked;
      return;
    }
    changingFallback = true;
    toggle.disabled = true;
    try {
      renderFallback(await request('api/fallback','POST',{id,enabled:toggle.checked}));
    } catch (error) {
      toggle.checked = !toggle.checked;
      show('pi-fallback-status',error.message);
    } finally {
      toggle.disabled = false;
      changingFallback = false;
    }
  }
  $('pi-fallback-enabled').onchange = () => changeFallback('', $('pi-fallback-enabled'));
  async function refresh() {
    clearTimeout(timer);
    if (busy || !visible || document.hidden) return;
    busy = true;
    $('pi-refresh').disabled = true;
    try {
      await Promise.all([request('api/status').then(render),refreshCarrier(),refreshFallback()]);
    } catch {
      setState('pi-online','暂不可达','offline');
      $('pi-restart').disabled = true;
    } finally {
      busy = false;
      $('pi-refresh').disabled = false;
      if (visible && !document.hidden) timer = setTimeout(refresh,(restartUntil || carrierWatching) ? 2000 : 10000);
    }
  }
  $('pi-refresh').onclick = refresh;
  $('pi-restart').onclick = () => {
    $('pi-confirm').returnValue = 'cancel';
    $('pi-confirm').showModal();
  };
  $('pi-confirm').addEventListener('close',async () => {
    if ($('pi-confirm').returnValue !== 'restart' || restartUntil) return;
    restartFrom = lastInstance;
    restartUntil = Date.now() + 20000;
    $('pi-restart').disabled = true;
    show('pi-result','正在重启小屏…');
    try {
      await request('api/restart-display','POST');
    } catch (error) {
      restartUntil = 0;
      show('pi-result',error.message);
    }
    refresh();
  });
  function sendHeight() {
    const height = Math.ceil($('pi-main').getBoundingClientRect().height);
    if (parentOrigin && height) parent.postMessage({type:'jz:pi-height',height},parentOrigin);
  }
  if (embedded) {
    new ResizeObserver(sendHeight).observe($('pi-main'));
    addEventListener('message',event => {
      if (event.source !== parent || !parentOrigins.has(event.origin) || event.data?.type !== 'jz:pi-visible') return;
      parentOrigin = event.origin;
      visible = event.data.visible === true;
      sendHeight();
      if (visible) refresh();
      else clearTimeout(timer);
    });
  }
  document.addEventListener('visibilitychange',refresh);
  refresh();
})();
