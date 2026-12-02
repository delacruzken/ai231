(function(){const s=document.createElement("link").relList;if(s&&s.supports&&s.supports("modulepreload"))return;for(const o of document.querySelectorAll('link[rel="modulepreload"]'))t(o);new MutationObserver(o=>{for(const r of o)if(r.type==="childList")for(const a of r.addedNodes)a.tagName==="LINK"&&a.rel==="modulepreload"&&t(a)}).observe(document,{childList:!0,subtree:!0});function n(o){const r={};return o.integrity&&(r.integrity=o.integrity),o.referrerPolicy&&(r.referrerPolicy=o.referrerPolicy),o.crossOrigin==="use-credentials"?r.credentials="include":o.crossOrigin==="anonymous"?r.credentials="omit":r.credentials="same-origin",r}function t(o){if(o.ep)return;o.ep=!0;const r=n(o);fetch(o.href,r)}})();const ne="me3_ui_token",Q=new Set(["queued","running","needs_input","needs_approval"]);function be(){return localStorage.getItem(ne)||""}function Z(e){localStorage.setItem(ne,e)}function Te(){localStorage.removeItem(ne)}async function Le(){const e=new URLSearchParams(location.search).get("token");if(e)return Z(e),e;try{const s=await fetch("/api/ui-bootstrap");if(s.ok){const n=await s.json(),t=(n.token||"").trim();if(t)return Z(t),t;if(!n.require_token)return Te(),""}}catch{}return be()}let se="";function U(){return se||be()}const _e=document.querySelector("#app");let d={state:"off",enabled:!1,readiness:{audio:"degraded",vad:"degraded",asr:"degraded",tts:"degraded"},degraded:!0,transcript:[],mic_muted:!1},_=!1,b=null,A=!1,D=[],ee=[],v=[],ye="",x=!1,E=[],Ee=0,te=null,K=null;const q=new Map;let N=null;const Me=18,xe=2;let W=0,F=null,P={},M=null,$="",j=null,L=null,R=null;function qe(){const e=document.activeElement;return!(e instanceof HTMLInputElement||e instanceof HTMLTextAreaElement)||!e.id?null:{id:e.id,start:e.selectionStart??0,end:e.selectionEnd??0}}function Ce(e){if(!e)return;const s=document.getElementById(e.id);if(s instanceof HTMLInputElement||s instanceof HTMLTextAreaElement){s.focus();try{s.setSelectionRange(e.start,e.end)}catch{}}}function I(e=!1){const s={Authorization:`Bearer ${U()}`};return e&&(s["Content-Type"]="application/json"),s}async function oe(e){var s,n;try{const t=await e.json();if(typeof(t==null?void 0:t.detail)=="string")return t.detail;if((s=t==null?void 0:t.detail)!=null&&s.message)return String(t.detail.message);if((n=t==null?void 0:t.error)!=null&&n.message)return String(t.error.message)}catch{}return`Request failed (${e.status})`}function ie(e){if(!(e!=null&&e.id))return;const s=v.findIndex(n=>n.id===e.id);s>=0?v=[...v.slice(0,s),{...v[s],...e},...v.slice(s+1)]:v=[e,...v].slice(0,20),$e()}function Y(){return v.some(e=>Q.has(e.status))}function $e(){if(Y()){if(L!=null)return;L=window.setInterval(()=>{k(),!Y()&&L!=null&&(window.clearInterval(L),L=null)},4e3)}else L!=null&&(window.clearInterval(L),L=null)}function we(e){e&&(te=e,K!=null&&window.clearTimeout(K),K=window.setTimeout(()=>{te=null,K=null,c()},8e3))}function le(e){const s=(e.specification||e.id||"job").trim().split(`
`)[0];if(!s)return e.id.slice(0,8);if(s.length<=160)return s;const n=s.slice(0,160),t=n.lastIndexOf(" ");return`${t>100?n.slice(0,t):n}…`}function Oe(e,s){const n=String(e||"").trim();if(!n)return"";if(/^\s*[\[{]/.test(n)||n.includes("{'type'")||n.includes('"type": "text"'))return s==="completed"?"":"Build failed (see logs).";const t=n.split(/\n/).map(i=>i.trim()).filter(Boolean),o=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\/?$/i,r=t.filter(i=>o.test(i)||/^\d+$/.test(i)&&i.length<=4).length;if(r>=2&&r>=Math.ceil(t.length/2))return s==="completed"?"":"Build failed (see logs).";const a=t.filter(i=>!o.test(i)&&!(/^\d+$/.test(i)&&i.length<=4)).join(" ").replace(/\s+/g," ").trim();return a.length<12||s==="completed"&&!/^build finished/i.test(a)?"":a.length>160?`${a.slice(0,160)}…`:a}function ce(e){return e==="completed"?"done":e==="needs_input"?"needs input":e==="needs_approval"?"needs approval":e.replace(/_/g," ")}function Ae(e){const s=J(e);if(!s)return"";const n=Math.max(0,Math.floor((Date.now()-s.getTime())/1e3));if(n<60)return`${n}s`;const t=Math.floor(n/60),o=n%60;return t<60?`${t}:${String(o).padStart(2,"0")}`:`${Math.floor(t/60)}h ${t%60}m`}function Ne(e,s){const n=J(e),t=J(s);if(!n||!t)return"";const o=Math.max(0,Math.floor((t.getTime()-n.getTime())/1e3));if(o<60)return`${o}s`;const r=Math.floor(o/60),a=o%60;return`${r}:${String(a).padStart(2,"0")}`}function de(e){const s=e.created_at||e.updated_at||e.updated_at_local;if(e.status==="queued"||e.status==="running"){const n=Ae(s);return n?`↑ ${n}`:"live"}if(e.status==="needs_input"||e.status==="needs_approval")return"waiting on you";if(e.status==="completed"){const n=Ne(e.created_at,e.updated_at||e.updated_at_local);return n?`took ${n}`:"done"}return e.status==="failed"?"failed":Re(e.updated_at_local||e.updated_at||e.created_at)}function J(e){if(!e)return null;const s=new Date(e);return Number.isNaN(s.getTime())?null:s}function Re(e){const s=J(e);if(!s)return"";const n=Math.round((Date.now()-s.getTime())/1e3);if(n<10)return"just now";if(n<60)return`${n}s ago`;const t=Math.round(n/60);if(t<60)return`${t}m ago`;const o=Math.round(t/60);return o<48?`${o}h ago`:s.toLocaleDateString([],{month:"short",day:"numeric"})}function Pe(e){const s=J(e);if(!s)return e;const n=Math.round((s.getTime()-Date.now())/1e3);if(n<=0){const o=Math.abs(n);return o<60?"due now":o<3600?`${Math.round(o/60)}m overdue`:`${Math.round(o/3600)}h overdue`}if(n<60)return`in ${n}s`;if(n<3600){const o=Math.floor(n/60),r=n%60;return r?`in ${o}m ${r}s`:`in ${o}m`}if(n<86400){const o=Math.floor(n/3600),r=Math.round(n%3600/60);return r?`in ${o}h ${r}m`:`in ${o}h`}return`in ${Math.round(n/86400)}d`}async function k(){const e=U();if(e)try{const[s,n,t]=await Promise.all([fetch("/api/timers",{headers:{Authorization:`Bearer ${e}`}}),fetch("/api/notes",{headers:{Authorization:`Bearer ${e}`}}),fetch("/api/jobs",{headers:{Authorization:`Bearer ${e}`}})]);if(s.ok&&(D=(await s.json()).timers||[]),n.ok&&(ee=(await n.json()).notes||[]),t.ok){const o=await t.json();ye=o.provider||"",v=o.jobs||[]}$e(),(D.length||Y())&&st(),c()}catch{}}function H(e){const s=[];for(const n of e){const t=n.role||"user",o=n.type==="partial"||n.partial===!0,r=s[s.length-1];if(!!r&&(r.type==="partial"||r.partial===!0)&&(r.role||"user")===t){const i=r.ts||n.ts;s[s.length-1]=o?{...n,role:t,ts:i}:{...n,role:t,type:"final",partial:!1,final:!0,ts:i}}else r&&!o&&(r.role||"user")===t&&!(r.type==="partial"||r.partial===!0)&&ue(r.text)===ue(n.text)?s[s.length-1]={...r,...n,role:t,type:"final",partial:!1,final:!0,ts:r.ts||n.ts}:s.push(o?{...n,role:t}:{...n,role:t,type:n.type||"final",final:!0})}return s}function re(e){if(!e)return"";const s=new Date(e);return Number.isNaN(s.getTime())?"":s.toLocaleTimeString([],{hour:"numeric",minute:"2-digit",second:"2-digit"})}function De(e){const s=["Conversation"];for(const n of H(e)){const t=(n.text||"").trim();if(!t)continue;const o=(n.role||"user")==="assistant"?"Kaki":"You",r=re(n.ts);s.push(o),r&&s.push(r),s.push(t)}return s.join(`
`)}async function je(){const e=De(d.transcript||[]);if(e==="Conversation")return!1;try{return await navigator.clipboard.writeText(e),!0}catch{const s=document.createElement("textarea");s.value=e,s.setAttribute("readonly",""),s.style.position="fixed",s.style.left="-9999px",document.body.appendChild(s),s.select();let n=!1;try{n=document.execCommand("copy")}finally{document.body.removeChild(s)}return n}}function ue(e){return String(e||"").toLowerCase().replace(/[^a-z0-9\s]/g,"").trim()}function w(e,s="info",n){const t=++Ee;E=[...E.slice(-4),{id:t,text:e,tone:s,jobId:n}],n&&we(n),c(),window.setTimeout(()=>{E=E.filter(o=>o.id!==t),c()},9e3)}function Je(e){d.transcript=H([...d.transcript||[],e])}function Ue(e){const s=[];let n=[];for(const t of e){const o=t.role||"user",r=(t.kind||"")==="notification"||(t.kind||"")==="clarify";(o==="user"&&!r||r)&&n.length&&(s.push(n),n=[]),n.push(t)}return n.length&&s.push(n),s}function Ie(e){const s=Ue(e),n=[];return s.forEach((t,o)=>{for(const r of t){const a=(r.role||"user")==="assistant",i=o*10+(a?2:1);n.push({row:r,score:i})}}),n.sort((t,o)=>o.score-t.score),n.map(t=>t.row)}function He(){const e=document.querySelector("#transcript");if(!(e instanceof HTMLElement))return;const s=()=>{e.scrollTop=0};s(),requestAnimationFrame(()=>{s(),requestAnimationFrame(s)})}function Be(e){return String(e.turn_id||e.ts||e.segment_id||e.text||"assistant").slice(0,96)}function Ke(e,s,n){const t=q.get(e);if(!t){const o=!n||d.state==="speaking"||d.state==="thinking"||x;q.set(e,{target:s,shownLen:o?0:s.length,final:n}),o&&fe();return}s.startsWith(t.target.slice(0,Math.min(t.shownLen,t.target.length)))?t.target=s:!s.startsWith(t.target)&&!t.target.startsWith(s)?(t.target=s,t.shownLen=0):(t.target=s,t.shownLen=Math.min(t.shownLen,s.length)),t.final=n,t.shownLen<t.target.length&&fe()}function Fe(e){for(const s of[...q.keys()])e.has(s)||q.delete(s)}function fe(){N==null&&(N=window.setInterval(()=>{let e=!1;for(const n of q.values())n.shownLen<n.target.length&&(n.shownLen=Math.min(n.target.length,n.shownLen+xe),e=!0);const s=[...q.values()].some(n=>n.shownLen<n.target.length);e&&c(),!s&&N!=null&&(window.clearInterval(N),N=null,e||c())},Me))}function pe(e,s,n){const t=e.role||"user",o=e.type==="final"||e.final===!0?"final":e.type==="partial"||e.partial===!0?"partial":"final",r=t==="assistant"?"Kaki":"You",a=s??(e.text||""),i=n?'<span class="caret" aria-hidden="true"></span>':"",l=!n&&o==="partial"?'<span class="live" aria-hidden="true"></span>':"",y=re(e.ts),S=y?`<time class="ts" datetime="${m(e.ts||"")}">${u(y)}</time>`:"";return`<div class="turn ${o} role-${m(t)}${n?" typing":""}">
    <div class="meta"><span class="who">${r}</span>${S}</div>
    <div class="bubble">${u(a)}${i}${l}</div>
  </div>`}function ze(){if(d.state!=="thinking"&&!x)return!1;const e=H(d.transcript||[]);let s=-1;for(let n=e.length-1;n>=0;n--)if((e[n].role||"user")==="user"){s=n;break}if(s>=0){for(let n=s+1;n<e.length;n++)if((e[n].role||"")==="assistant"&&(e[n].text||"").trim())return!1}return!0}function We(){return d.state==="thinking"?"Thinking…":"Working…"}function Ye(){const e=v.length===0?'<div class="empty">No jobs yet — ask Kaki to start one.</div>':v.slice(0,8).map(t=>{const o=t.status==="needs_input"||t.status==="needs_approval",r=Q.has(t.status),a=te===t.id?" flash":"",i=M===t.id,l=j===t.id,y=de(t),S=t.status==="queued"||t.status==="running"?'<span class="job-live" aria-hidden="true"></span>':"",C=P[t.id]??"";return`<div class="job-card status-${m(t.status)}${a}" data-job-id="${m(t.id)}">
              <div class="job-card-top">
                <span class="status-pill status-${m(t.status)}">${S}${u(ce(t.status))}</span>
                ${y?`<span class="job-when">${u(y)}</span>`:""}
              </div>
              <div class="job-title">${u(le(t))}</div>
              ${t.pending_user_request?`<div class="job-ask">${u(t.pending_user_request)}</div>`:""}
              ${(()=>{if(!(t.status==="completed"||t.status==="failed"))return"";const B=Oe(t.outcome,t.status);return B?`<div class="job-outcome">${u(B)}</div>`:""})()}
              ${o?`<div class="job-reply">
                      <textarea
                        id="job-reply-${m(t.id)}"
                        data-job-reply="${m(t.id)}"
                        rows="2"
                        placeholder="${t.status==="needs_approval"?"Optional note, or leave blank to approve":"Your reply…"}"
                        ${i?"disabled":""}
                      >${u(C)}</textarea>
                      <div class="job-actions">
                        <button type="button" class="btn-primary" data-job-reply-send="${m(t.id)}" ${i?"disabled":""}>${i?"Sending…":"Reply"}</button>
                        <button type="button" data-job-approve="${m(t.id)}" ${i?"disabled":""}>Approve</button>
                      </div>
                    </div>`:""}
              ${r?`<div class="job-actions job-actions-secondary">
                      ${l?`<span class="job-confirm-label">Cancel this job?</span>
                             <button type="button" class="btn-danger" data-job-cancel-yes="${m(t.id)}" ${i?"disabled":""}>${i?"Cancelling…":"Yes, cancel"}</button>
                             <button type="button" data-job-cancel-no="${m(t.id)}" ${i?"disabled":""}>Keep</button>`:`<button type="button" data-job-cancel="${m(t.id)}" ${i?"disabled":""}>Cancel</button>`}
                    </div>`:""}
            </div>`}).join(""),s=v.find(t=>Q.has(t.status)),n=s?`<div class="jobs-live-banner status-${m(s.status)}" aria-live="polite">
         <span class="job-live" aria-hidden="true"></span>
         <strong>${u(ce(s.status))}</strong>
         <span>${u(de(s))}</span>
         <span class="jobs-live-title">${u(le(s))}</span>
       </div>`:v.some(t=>t.status==="completed")?`<div class="jobs-live-banner status-completed" aria-live="polite">
           <strong>done</strong>
           <span>latest build finished</span>
         </div>`:"";return`<div class="side-panel jobs-panel">
    <h2>Jobs <span class="who">${u(ye||"—")}</span></h2>
    ${n}
    ${$?`<div class="form-error" role="alert">${u($)}</div>`:""}
    <div class="job-list">${e}</div>
  </div>`}let g=null,p=null,h={busy:!1,pct:0,label:"",error:""};function ke(){return!!p&&(p.state==="queued"||p.state==="indexing")}async function V(){if(U())try{const e=await fetch("/api/documents",{headers:I()});if(!e.ok)return;const s=await e.json();g=s.summary||null,p=s.job||null,c()}catch{}}function me(e){return e>=1048576?`${(e/1048576).toFixed(e>=1e8?0:1)} MB`:`${Math.max(1,Math.round(e/1024))} KB`}function X(e){if(!e.length||h.busy||ke())return;const s=e.length===1&&/\.zip$/i.test(e[0].file.name),n=e.reduce((a,i)=>a+i.file.size,0),t=new XMLHttpRequest;let o;if(s)t.open("PUT",`/api/documents/raw?name=${encodeURIComponent(e[0].file.name.replace(/\.zip$/i,""))}`),t.setRequestHeader("Content-Type","application/zip"),o=e[0].file;else{t.open("POST","/api/documents/files");const a=new FormData;for(const i of e)a.append("files",i.file,i.file.name);a.append("paths",JSON.stringify(e.map(i=>i.path))),o=a}t.setRequestHeader("Authorization",`Bearer ${U()}`),h={busy:!0,pct:0,label:s?`${e[0].file.name} (${me(n)})`:`${e.length} files (${me(n)})`,error:""},c(),t.upload.onprogress=a=>{if(!a.lengthComputable)return;const i=Math.min(100,Math.round(a.loaded/a.total*100));i!==h.pct&&(h.pct=i,c())};const r=a=>{h={...h,busy:!1,error:a},c(),window.setTimeout(()=>void V(),400)};t.onerror=()=>r("Upload failed (network error)"),t.onload=()=>{var i;if(t.status===202){try{p=JSON.parse(t.responseText)}catch{}r("");return}let a=`Upload failed (${t.status})`;try{const l=(i=JSON.parse(t.responseText))==null?void 0:i.detail;typeof l=="string"&&(a=l)}catch{}r(a)},t.send(o)}async function Ve(e){const s=[],n=async(o,r)=>{if(o.isFile){const a=await new Promise((i,l)=>o.file(i,l));s.push({file:a,path:r+a.name})}else if(o.isDirectory){const a=o.createReader();for(;;){const i=await new Promise((l,y)=>a.readEntries(l,y));if(!i.length)break;for(const l of i)await n(l,`${r}${o.name}/`)}}},t=Array.from(e.items||[]).map(o=>{var r;return(r=o.webkitGetAsEntry)==null?void 0:r.call(o)}).filter(Boolean);if(t.length)for(const o of t)await n(o,"");else for(const o of Array.from(e.files))s.push({file:o,path:o.name});return s}function he(e){return`<div class="doc-bar"><div class="doc-bar-fill" style="width:${Math.max(0,Math.min(100,e))}%"></div></div>`}function Ge(){const e=ke(),s=h.busy||e,n=[];if(h.busy)n.push(`<div class="doc-line">Uploading ${u(h.label)} · ${h.pct}%</div>${he(h.pct)}`);else if(e&&p){const o=p.total?Math.round(p.done/p.total*100):0;n.push(`<div class="doc-line">Indexing ${p.done} / ${p.total} files · ${p.chunks??0} sections</div>${he(o)}<div class="doc-hint">You can already ask questions; answers cover what is indexed so far.</div>`)}const t=h.error||((p==null?void 0:p.state)==="failed"?p.error||"Indexing failed":"");if(t&&n.push(`<div class="doc-error">${u(t)}</div>`),g&&!e){const o=Object.entries(g.formats||{}).sort((r,a)=>a[1]-r[1]).slice(0,6).map(([r,a])=>`${r} ${a}`).join(", ");n.push(`<div class="doc-line">${g.name===`${g.file_count} files`?"":`<strong>${u(g.name)}</strong> · `}${g.file_count} files · ${g.chunk_count} sections</div>`+(o?`<div class="doc-hint">${u(o)}${g.skipped?` · ${g.skipped} skipped`:""}</div>`:""))}else!g&&!e&&!h.busy&&n.push('<div class="empty">No documents loaded</div>');return`
    <div class="side-panel docs-panel" id="docs-drop">
      <h2>Documents</h2>
      ${n.join("")}
      <div class="doc-actions">
        <button type="button" id="doc-pick" ${s?"disabled":""}>Upload zip or files</button>
        <button type="button" id="doc-pick-folder" ${s?"disabled":""}>Upload folder</button>
        <button type="button" id="doc-clear" ${s||!g?"disabled":""}>Clear</button>
      </div>
      <div class="doc-hint">or drop a zip, files, or a folder here</div>
      <input type="file" id="doc-input" multiple hidden />
      <input type="file" id="doc-folder" multiple hidden webkitdirectory />
    </div>`}function Xe(){var o,r,a;const e=i=>Array.from(i.files||[]).map(l=>({file:l,path:l.webkitRelativePath||l.name})),s=document.querySelector("#doc-input"),n=document.querySelector("#doc-folder");(o=document.querySelector("#doc-pick"))==null||o.addEventListener("click",()=>s==null?void 0:s.click()),(r=document.querySelector("#doc-pick-folder"))==null||r.addEventListener("click",()=>n==null?void 0:n.click()),s==null||s.addEventListener("change",()=>X(e(s))),n==null||n.addEventListener("change",()=>X(e(n))),(a=document.querySelector("#doc-clear"))==null||a.addEventListener("click",async()=>{if(!window.confirm("Remove the loaded documents?"))return;const i=await fetch("/api/documents",{method:"DELETE",headers:I()});i.ok?h.error="":h.error=await oe(i),p=null,await V()});const t=document.querySelector("#docs-drop");t==null||t.addEventListener("dragover",i=>{i.preventDefault(),t.classList.add("drag")}),t==null||t.addEventListener("dragleave",()=>t.classList.remove("drag")),t==null||t.addEventListener("drop",i=>{i.preventDefault(),t.classList.remove("drag");const l=i.dataTransfer;l&&Ve(l).then(X)})}function c(){const e=qe(),s=Object.entries(d.readiness||{}).map(([f,T])=>`<span class="badge ${T}">${f}: ${T}</span>`).join(""),n=D.length===0?'<div class="empty">No active timers</div>':D.map(f=>{const T=f.label||f.id.slice(0,8),G=Pe(f.deadline_at);return`<div class="task-row"><span class="who">timer</span> ${u(T)} · <span class="timer-countdown">${u(G)}</span></div>`}).join(""),t=ee.length===0?'<div class="empty">No notes yet</div>':ee.slice(0,8).map(f=>`<div class="task-row"><span class="who">note</span> ${u((f.title?f.title+": ":"")+(f.body||""))}</div>`).join(""),o=Ie(H(d.transcript||[])),r=ze(),a=new Set,i=r?`<div class="turn pending role-assistant" aria-live="polite" aria-busy="true">
         <div class="meta"><span class="who">Kaki</span><time class="ts">${u(re(new Date().toISOString()))}</time></div>
         <div class="bubble pending-bubble">
           <span class="spinner" aria-hidden="true"></span>
           <span class="pending-text">${u(We())}</span>
         </div>
       </div>`:"",l=o.map(f=>{if((f.role||"user")!=="assistant")return pe(f);const T=Be(f);a.add(T);const G=!(f.type==="partial"||f.partial===!0);Ke(T,f.text||"",G);const O=q.get(T),Se=O.shownLen<O.target.length||!O.final;return pe(f,O.target.slice(0,O.shownLen),Se)}).join("");Fe(a);const y=o.length===0&&!r?'<div class="empty">No transcript yet. Turn ON and speak, or Send text turn.</div>':`${i}${l}`,S=!!d.mic_muted,C=!!d.enabled&&_,B=E.length===0?"":`<div class="toast-stack" aria-live="polite">${E.map(f=>`<div class="toast tone-${m(f.tone)}" role="status">${u(f.text)}</div>`).join("")}</div>`;_e.innerHTML=`
    <header class="top">
      <div>
        <h1 class="brand">Kaki</h1>
      </div>
      <p class="conn ${_?"":"lost"}" id="conn">
        ${_?"Connected":"Connecting…"}
      </p>
    </header>
    ${B}

    <div class="layout">
      <aside class="col col-controls">
        <div class="toggle-wrap">
          <button type="button" class="toggle ${d.enabled?"on":"off"}" id="toggle" ${_?"":"disabled"}>
            ${d.enabled?"ON":"OFF"}
          </button>
          <div class="status-line state-${m(d.state)}${r?" pending":""}">status <strong>${u(d.state)}</strong>${r?'<span class="spinner inline" aria-hidden="true"></span>':""}</div>
        </div>

        <button
          type="button"
          class="mic-btn ${S?"muted":"live"}"
          id="mic-mute"
          ${C?"":"disabled"}
          title="${S?"Unmute microphone":"Mute microphone (session stays on)"}"
        >
          ${S?"Mic muted":"Mic open"}
        </button>
        <p class="mic-hint">${S?"Mic muted for new questions — you can still barge in to stop Kaki mid-speech. Unmute to ask.":"Listening while ON. Speak over Kaki to interrupt. Headphones improve ASR + barge-in."}</p>

        <div class="badges">${s}</div>

        <div class="actions">
          <button type="button" id="probe" ${C?"":"disabled"}>Probe TTS</button>
          <button type="button" id="say" ${C?"":"disabled"}>Send text turn</button>
          <button type="button" id="refresh" ${_?"":"disabled"}>Refresh</button>
        </div>

        <div class="side-panel">
          <h2>Timers</h2>
          ${n}
        </div>
        <div class="side-panel">
          <h2>Notes</h2>
          ${t}
        </div>
        ${Ge()}
        ${Ye()}
      </aside>

      <main class="col col-conversation">
        <section class="transcript-panel">
          <div class="panel-heading">
            <h2>Conversation</h2>
            <button
              type="button"
              class="copy-log ${Date.now()<W?"copied":""}"
              id="copy-log"
              ${o.length===0?"disabled":""}
              title="Copy conversation log (oldest → newest)"
            >${Date.now()<W?"Copied":"Copy log"}</button>
          </div>
          <div class="transcript" id="transcript">${y}</div>
        </section>
        <details class="diagnostics">
          <summary>Diagnostics</summary>
          <div class="token-bar">
            <input id="token" type="password" placeholder="Override UI token (optional)" value="" />
            <button type="button" id="save-token">Save override</button>
          </div>
          <pre>${u(JSON.stringify(d,null,2))}</pre>
        </details>
      </main>
    </div>
  `,Qe(),Xe(),Ce(e),He()}function Qe(){var e,s,n,t,o,r,a;(e=document.querySelector("#save-token"))==null||e.addEventListener("click",()=>{const i=document.querySelector("#token").value.trim();i&&(se=i,Z(i)),ae()}),(s=document.querySelector("#toggle"))==null||s.addEventListener("click",()=>{z({type:"set_enabled",enabled:!d.enabled})}),(n=document.querySelector("#mic-mute"))==null||n.addEventListener("click",()=>{z({type:"set_mic_muted",muted:!d.mic_muted})}),(t=document.querySelector("#probe"))==null||t.addEventListener("click",()=>{z({type:"probe",text:"Session is on."})}),(o=document.querySelector("#say"))==null||o.addEventListener("click",async()=>{const i=window.prompt("User text turn");if(i){x=!0,c();try{await fetch("/api/say",{method:"POST",headers:I(!0),body:JSON.stringify({text:i})})}catch{x=!1,c()}}}),(r=document.querySelector("#refresh"))==null||r.addEventListener("click",()=>{z({type:"get_session"}),k()}),(a=document.querySelector("#copy-log"))==null||a.addEventListener("click",()=>{je().then(i=>{if(!i){w("Could not copy conversation log","warn");return}W=Date.now()+1600,F!=null&&window.clearTimeout(F),F=window.setTimeout(()=>{W=0,F=null,c()},1600),w("Conversation log copied","ok")})}),document.querySelectorAll("[data-job-reply]").forEach(i=>{i.addEventListener("input",()=>{const l=i.dataset.jobReply;l&&(P[l]=i.value)})}),document.querySelectorAll("[data-job-reply-send]").forEach(i=>{i.addEventListener("click",()=>{const l=i.dataset.jobReplySend;l&&ve(l,P[l]||"",!1)})}),document.querySelectorAll("[data-job-approve]").forEach(i=>{i.addEventListener("click",()=>{const l=i.dataset.jobApprove;if(!l)return;const y=(P[l]||"").trim()||"approved";ve(l,y,!0)})}),document.querySelectorAll("[data-job-cancel]").forEach(i=>{i.addEventListener("click",()=>{const l=i.dataset.jobCancel;l&&(j=l,c())})}),document.querySelectorAll("[data-job-cancel-no]").forEach(i=>{i.addEventListener("click",()=>{j=null,c()})}),document.querySelectorAll("[data-job-cancel-yes]").forEach(i=>{i.addEventListener("click",()=>{const l=i.dataset.jobCancelYes;l&&Ze(l)})})}async function ve(e,s,n){if(M==null){M=e,$="",c();try{const t=await fetch(`/api/jobs/${e}/respond`,{method:"POST",headers:I(!0),body:JSON.stringify({response:s,approve:n})});if(!t.ok){const a=await oe(t);$=a,w(a,"warn",e);return}const o=await t.json(),r=o.job||o;r!=null&&r.id&&ie(r),delete P[e],w(n?"Job approved":"Reply sent","ok",e),k()}catch{$="Could not reach the server",w($,"warn",e)}finally{M=null,c()}}}async function Ze(e){if(M==null){M=e,$="",c();try{const s=await fetch(`/api/jobs/${e}/cancel`,{method:"POST",headers:I()});if(!s.ok){const o=await oe(s);$=o,w(o,"warn",e);return}const n=await s.json(),t=n.job||n;t!=null&&t.id&&ie(t),j=null,w("Job cancelled","info",e),k()}catch{$="Could not reach the server",w($,"warn",e)}finally{M=null,j=null,c()}}}function u(e){return e.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;")}function m(e){return u(e).replace(/'/g,"&#39;")}function et(e){const s=e.state||"off";(s==="thinking"||s==="speaking"||s==="off")&&(x=!1),d={state:s,enabled:!!e.enabled,readiness:e.readiness||d.readiness,degraded:!!e.degraded,transcript:H(e.transcript||d.transcript),last_error:e.last_error,utterance_generation:e.utterance_generation,mic_muted:!!e.mic_muted},c()}function tt(e){var s;if(e.type==="documents"){const{type:n,...t}=e;p=t,e.state==="ready"||e.state==="failed"?V():c();return}if(e.type==="session"||e.state)et(e),k();else if(e.type==="transcript")(e.role||"")==="assistant"&&(e.text||"").trim()&&(x=!1),Je(e),c();else if(e.type==="turn_done"||e.type==="turn_cancelled"||e.type==="error")x=!1,e.type==="error"&&e.message&&(d.last_error=String(e.message)),c();else if(e.type==="readiness")d.readiness=e.readiness||d.readiness,c();else if(e.type==="notification"){const n=String(((s=e.payload)==null?void 0:s.message)||e.message||"").trim();if(n){const t=String(e.status||"");w(n,t==="failed"?"warn":t==="completed"?"ok":"info",e.job_id?String(e.job_id):void 0)}k()}else if(e.type==="notification_delivered"||e.type==="tool_result")k();else if(e.type==="job_update"){const n=e.job||{};n.id&&(ie(n),c());const t=String(n.status||"");if((t==="completed"||t==="failed")&&!E.some(o=>o.jobId&&n.id&&o.jobId===String(n.id))){const o=String(n.specification||n.id||"job").split(`
`)[0].slice(0,72);w(t==="completed"?`Job finished: ${o}`:`Job failed: ${o}`,t==="failed"?"warn":"ok",n.id?String(n.id):void 0)}else n.id&&(t==="completed"||t==="failed")&&we(String(n.id));k()}}function z(e){b&&b.readyState===WebSocket.OPEN&&b.send(JSON.stringify(e))}function ge(){_=!1,d={...d,enabled:!1,state:"off"},c()}function nt(){if(A)return;if(A=!0,b){try{b.onclose=null,b.close()}catch{}b=null}const e=U(),n=`${location.protocol==="https:"?"wss":"ws"}://${location.host}/ws/session?token=${encodeURIComponent(e)}`;b=new WebSocket(n),b.onopen=()=>{A=!1,_=!0,c(),k(),V()},b.onclose=()=>{A=!1,ge(),setTimeout(()=>{ae()},1500)},b.onerror=()=>{A=!1,ge()},b.onmessage=t=>{try{tt(JSON.parse(t.data))}catch{}}}async function ae(){se=await Le(),c(),nt()}function st(){R==null&&(R=window.setInterval(()=>{D.length||Y()?c():R!=null&&(window.clearInterval(R),R=null)},1e3))}c();ae();
