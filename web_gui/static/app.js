const form1 = document.getElementById('trigger1Form');
const form2 = document.getElementById('trigger2Form');
const form3 = document.getElementById('trigger3Form');

const btn1 = document.getElementById('runBtn1');
const btn2 = document.getElementById('runBtn2');
const btn3 = document.getElementById('runBtn3');

const log = document.getElementById('log');

const genInvoices = document.getElementById('genInvoices');
const sendEmails = document.getElementById('sendEmails');

const t2GenInvoices = document.getElementById('t2GenInvoices');
const t2SendEmails = document.getElementById('t2SendEmails');
const t3SendEmails = document.getElementById('t3SendEmails');

const statusBar = document.getElementById('statusBar');
const acquireBtn = document.getElementById('acquireBtn');

const HEARTBEAT_MS = 10000;
let heartbeatTimer = null;
let currentStatus = null;
let activeEventSource = null;

function generateClientId() {
     if (window.crypto && typeof window.crypto.randomUUID === 'function') {
          return window.crypto.randomUUID();
     }

     // fallback pro starší prohlížeče
     return 'xxxxxxxxyxxx'.replace(/[xy]/g, function (c) {
          const r = Math.random() * 16 | 0;
          const v = c === 'x' ? r : (r & 0x3 | 0x8);
          return v.toString(16);
     });
}

let clientId = localStorage.getItem('web_gui_client_id');
if (!clientId) {
     clientId = generateClientId();
     localStorage.setItem('web_gui_client_id', clientId);
}

function addLog(message, level = "info") {
     const div = document.createElement("div");
     div.className = level;
     div.textContent = (message || "").replace(/<br\s*\/?>/gi, '');
     log.appendChild(div);
     log.scrollTop = log.scrollHeight;
}

function formatDateTime(value) {
     if (!value) return '—';
     const d = new Date(value);
     if (Number.isNaN(d.getTime())) return value;
     return d.toLocaleString('cs-CZ');
}

function syncSendEmailsEnabled() {
     const enabled = genInvoices.checked;
     sendEmails.disabled = !enabled;
     if (!enabled) sendEmails.checked = false;
}

function syncTrigger2SendEmailsEnabled() {
     const enabled = t2GenInvoices.checked;
     t2SendEmails.disabled = !enabled;
     if (!enabled) t2SendEmails.checked = false;
}

function setAllControlsDisabled(disabled) {
     btn1.disabled = disabled;
     btn2.disabled = disabled;
     btn3.disabled = disabled;

     genInvoices.disabled = disabled;
     sendEmails.disabled = disabled;

     t2GenInvoices.disabled = disabled;
     t2SendEmails.disabled = disabled;

     t3SendEmails.disabled = disabled;

     if (!disabled) {
          syncSendEmailsEnabled();
          syncTrigger2SendEmailsEnabled();
     }
}

function isMeOperator(status) {
     return !!status?.operator?.is_me;
}

function isJobRunning(status) {
     return !!status?.job?.running;
}

function getOperatorLabel(status) {
     const op = status?.operator;
     if (!op?.active) return 'Nikdo';

     const ip = op.ip || 'neznámá IP';
     const ua = op.user_agent || 'Neznámý klient';
     const since = formatDateTime(op.acquired_at);

     return `${ip} (${ua}), od ${since}`;
}

function renderStatus(status) {
     currentStatus = status;

     if (!statusBar) return;

     const op = status?.operator || {};
     const job = status?.job || {};

     let stateClass = 'status-free';
     let stateText = 'Volno';
     let detailText = 'Aplikace je připravena.';

     if (job.running) {
          stateClass = 'status-running';
          stateText = 'Probíhá zpracování';
          detailText = `Aktivní klient: ${getOperatorLabel(status)}`;
     } else if (op.active) {
          stateClass = op.is_me ? 'status-mine' : 'status-busy';
          stateText = op.is_me ? '' : 'Aplikace je používána';
          detailText = `Aktivní klient: ${getOperatorLabel(status)}`;
     }

     statusBar.className = `statusbar ${stateClass}`;
     statusBar.innerHTML = `
          <div class="statusbar-title">${stateText}</div>
          <div class="statusbar-detail">${detailText}</div>
     `;

     if (acquireBtn) {
          const canAcquire = !job.running && (!op.active || !op.is_me);
          acquireBtn.hidden = !canAcquire;
          acquireBtn.disabled = false;
     }

     const allowControls = isMeOperator(status) && !isJobRunning(status);
     setAllControlsDisabled(!allowControls);
}

async function fetchStatus() {
     const resp = await fetch(`/status?client_id=${encodeURIComponent(clientId)}`, {
          cache: 'no-store'
     });

     if (!resp.ok) {
          throw new Error(`Status HTTP ${resp.status}`);
     }

     return await resp.json();
}

async function acquireControl(showLog = false) {
     const resp = await fetch('/acquire', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ client_id: clientId })
     });

     let data = {};
     try {
          data = await resp.json();
     } catch (_) { }

     if (!resp.ok) {
          throw new Error(data?.error || `Acquire HTTP ${resp.status}`);
     }

     if (data.status) {
          renderStatus(data.status);
     }

     if (data.ok) {
          startHeartbeat();
          if (showLog) addLog('[UI] Ovládání převzato.', 'info');
     } else if (showLog) {
          addLog('[UI] Aplikaci právě používá jiný klient.', 'error');
     }

     return data;
}

async function sendHeartbeat() {
     const resp = await fetch('/heartbeat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ client_id: clientId })
     });

     let data = {};
     try {
          data = await resp.json();
     } catch (_) { }

     if (data.status) {
          renderStatus(data.status);
     }

     if (!resp.ok) {
          throw new Error(data?.error || `Heartbeat HTTP ${resp.status}`);
     }

     return data;
}

function startHeartbeat() {
     stopHeartbeat();

     heartbeatTimer = setInterval(async () => {
          try {
               const result = await sendHeartbeat();
               if (!result.ok && !isJobRunning(result.status)) {
                    stopHeartbeat();
               }
          } catch (_) {
               // ticho; stav se srovná při dalším refresh/status dotazu
          }
     }, HEARTBEAT_MS);
}

function stopHeartbeat() {
     if (heartbeatTimer) {
          clearInterval(heartbeatTimer);
          heartbeatTimer = null;
     }
}

async function releaseControl() {
     try {
          await fetch('/release', {
               method: 'POST',
               headers: { 'Content-Type': 'application/json' },
               body: JSON.stringify({ client_id: clientId })
          });
     } catch (_) {
          // ignore
     }
}

async function refreshStatusAndMaybeAcquire() {
     const status = await fetchStatus();
     renderStatus(status);

     if (!status?.job?.running && !status?.operator?.active) {
          await acquireControl(false);
          return;
     }

     if (status?.operator?.is_me) {
          startHeartbeat();
     }
}

genInvoices.addEventListener('change', syncSendEmailsEnabled);
t2GenInvoices.addEventListener('change', syncTrigger2SendEmailsEnabled);

syncSendEmailsEnabled();
syncTrigger2SendEmailsEnabled();

async function runJob(payload) {
     if (!currentStatus || !isMeOperator(currentStatus) || isJobRunning(currentStatus)) {
          addLog('[UI] Tento klient nyní nemá oprávnění ke spuštění.', 'error');
          return;
     }

     setAllControlsDisabled(true);

     log.innerHTML = '';
     addLog('[UI] Start…', 'info');

     const controller = new AbortController();
     const runTimeoutMs = 5000;
     const runTimer = setTimeout(() => controller.abort(), runTimeoutMs);

     let resp;
     try {
          resp = await fetch('/run', {
               method: 'POST',
               headers: { 'Content-Type': 'application/json' },
               body: JSON.stringify({
                    ...payload,
                    client_id: clientId
               }),
               signal: controller.signal
          });
     } catch (err) {
          const msg = (err && err.name === 'AbortError')
               ? `[UI] Server neodpovídá (timeout ${runTimeoutMs / 1000}s).`
               : '[UI] Server je nedostupný (nelze se připojit).';
          addLog(msg, 'error');
          clearTimeout(runTimer);
          renderStatus(currentStatus);
          return;
     } finally {
          clearTimeout(runTimer);
     }

     let data = {};
     try {
          data = await resp.json();
     } catch (_) { }

     if (!resp.ok) {
          addLog(`[UI] Chyba: ${data?.error || `nelze spustit job (HTTP ${resp.status})`}.`, 'error');
          try {
               const status = await fetchStatus();
               renderStatus(status);
          } catch (_) {
               setAllControlsDisabled(false);
          }
          return;
     }

     const jobId = data.job_id;
     if (!jobId) {
          addLog('[UI] Chyba: server nevrátil job_id.', 'error');
          try {
               const status = await fetchStatus();
               renderStatus(status);
          } catch (_) {
               setAllControlsDisabled(false);
          }
          return;
     }

     addLog('[UI] Připojuji SSE…', 'info');

     if (activeEventSource) {
          try { activeEventSource.close(); } catch (_) { }
          activeEventSource = null;
     }

     const es = new EventSource('/events/' + jobId);
     activeEventSource = es;

     let sseGotAnyMessage = false;
     const sseConnectTimeoutMs = 5000;

     const sseTimer = setTimeout(() => {
          if (!sseGotAnyMessage) {
               addLog(`[UI] Server je nedostupný / SSE se nepřipojilo (timeout ${sseConnectTimeoutMs / 1000}s).`, 'error');
               try { es.close(); } catch (_) { }
               activeEventSource = null;
               fetchStatus().then(renderStatus).catch(() => setAllControlsDisabled(false));
          }
     }, sseConnectTimeoutMs);

     es.onopen = () => addLog('[UI] SSE otevřeno.', 'info');

     es.onmessage = async (ev) => {
          sseGotAnyMessage = true;
          clearTimeout(sseTimer);

          try {
               const p = JSON.parse(ev.data);
               if (p.type === 'log') addLog(p.message, p.level || 'info');
               if (p.type === 'done') {
                    if (p.error) addLog('[UI] Dokončeno s chybou: ' + p.error, 'error');
                    else addLog('Dokončeno.', 'info');

                    try { es.close(); } catch (_) { }
                    activeEventSource = null;

                    try {
                         const status = await fetchStatus();
                         renderStatus(status);
                    } catch (_) {
                         setAllControlsDisabled(false);
                    }
               }
          } catch (err) {
               addLog(String(ev.data || err), 'error');
          }
     };

     es.onerror = async () => {
          clearTimeout(sseTimer);
          addLog('[UI] Spojení přerušeno / server nedostupný.', 'error');
          try { es.close(); } catch (_) { }
          activeEventSource = null;

          try {
               const status = await fetchStatus();
               renderStatus(status);
          } catch (_) {
               setAllControlsDisabled(false);
          }
     };

     try {
          const status = await fetchStatus();
          renderStatus(status);
     } catch (_) {
          // ignore
     }
}

form1.addEventListener('submit', (e) => {
     e.preventDefault();
     runJob({
          trigger: 'trigger1',
          generate_invoices: genInvoices.checked,
          send_emails: sendEmails.checked
     });
});

form2.addEventListener('submit', (e) => {
     e.preventDefault();
     runJob({
          trigger: 'trigger2',
          generate_invoices: t2GenInvoices.checked,
          send_emails: t2SendEmails.checked
     });
});

form3.addEventListener('submit', (e) => {
     e.preventDefault();
     runJob({
          trigger: 'trigger3',
          generate_invoices: true,
          send_emails: t3SendEmails.checked
     });
});

if (acquireBtn) {
     acquireBtn.addEventListener('click', async () => {
          try {
               await acquireControl(true);
          } catch (err) {
               addLog('[UI] Nepodařilo se převzít ovládání.', 'error');
          }
     });
}

window.addEventListener('beforeunload', () => {
     stopHeartbeat();
     releaseControl();
});

(async function init() {
     try {
          await refreshStatusAndMaybeAcquire();
     } catch (err) {
          statusBar.className = 'statusbar status-error';
          statusBar.innerHTML = `
               <div class="statusbar-title">Server nedostupný</div>
               <div class="statusbar-detail">Nepodařilo se načíst stav aplikace.</div>
          `;
          setAllControlsDisabled(true);
     }
})();