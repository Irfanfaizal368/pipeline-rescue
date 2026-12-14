const $ = id => document.getElementById(id);
const money = cents => (cents / 100).toLocaleString("en-US", {style:"currency", currency:"USD"});
const number = value => value.toLocaleString("en-US");
const actions = {drop:"Drop new fee",merge:"Merge fees",separate:"Keep separate",approve:"Approve report",reject:"Reject"};
const modes = {groq:"Groq · GPT-OSS 120B", fallback:"AI unavailable · Excerpts",extractive:"Excerpts only",abstained:"Insufficient evidence"};
const endpoint = key => `/api/incidents/${key}`;
let state, settings, busy = false, previewSeq = 0;

function add(parent,tag,text="",style="") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = style;
  parent.append(node);
  return node;
}

function status(message,style="") {
  $("status").textContent = message;
  $("status").className = style;
}

async function request(url,body) {
  const res = await fetch(url,body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {});
  if (!res.ok) {
    const data = await res.json().catch(()=>({}));
    throw new Error(typeof data.detail === "string" ? data.detail : "Request failed. Check your input and reload.");
  }
  return res.json();
}

function error(message) {
  $("error").hidden = !message;
  $("error").textContent = message;
}

async function run(label,task) {
  if (busy) return;
  busy = true;
  const previous = [$("status").textContent,$("status").className];
  document.querySelectorAll("button,select,input,textarea").forEach(node=>node.disabled=true);
  error("");
  status(label);
  try {
    await task();
  } catch (err) {
    status(...previous);
    error(err.message);
  } finally {
    busy = false;
    document.querySelectorAll("button,select,input,textarea").forEach(node=>node.disabled=false);
    $("live").disabled = !settings?.live;
  }
}

function cards(container,values) {
  container.replaceChildren();
  const row = add(container,"div","","cards");
  for (const [label,value,note] of values) {
    const box = add(row,"div");
    add(box,"small",label);
    add(box,"b",value);
    add(box,"span",note);
  }
}

function sample() {
  return {day:$("date").value,count:Number($("count").value),live:$("live").checked};
}

async function preview() {
  const seq = ++previewSeq;
  $("preview").replaceChildren();
  if (!$("sample").checkValidity()) return;
  const data = await request("/api/preview",sample());
  if (state || seq!==previewSeq) return;
  const {expected,affected,legacy,added} = data;
  cards($("preview"),[
    ["Source trips",number(expected.rows),"In pickup order"],
    ["Two charges",money(expected.total),"NYS + MTA zone fees"],
    ["New field at risk",money(expected.zone),`${number(affected)} nonzero MTA charges`]
  ]);
  $("schema").replaceChildren();
  legacy.forEach(name=>add($("schema"),"code",name));
  added.forEach(name=>add($("schema"),"code","+ "+name,"new"));
  status("Schema drift · 2 new fields","bad");
}

function evidence(node,result) {
  node.replaceChildren();
  add(node,"small",modes[result.mode]);
  add(node,"h2",node.id==="finding" ? "Why the fields differ" : "Dictionary results");
  add(node,"p",result.text);
  for (const source of result.sources) {
    const block = add(node,"blockquote");
    const link = add(block,"a",source.field+" ↗");
    link.href = source.url;
    link.target = "_blank";
    link.rel = "noopener";
    add(block,"p",source.quote);
  }
  if (node.id==="finding") {
    add(node,"hr");
    add(node,"p",`${number(state.change.both)} trips have both charges. The other new field, request_source, describes e-hail origin and is not part of the fee report.`,"foot");
  }
}

function plot(node,title,values,max) {
  const line = add(node,"div","","line");
  add(line,"h3",title);
  add(line,"span",`${money(values.state)} + ${money(values.zone)} = ${money(values.total)}`,"foot");
  const bar = add(node,"div","","bar");
  for (const field of ["state","zone"]) {
    add(bar,"span").style.width = `${Math.max(0,values[field])/max*100}%`;
  }
}

function workspace(last) {
  const node = $("work");
  node.replaceChildren();
  const expected = state.change.expected;
  const done = !!state.released;
  const rejected = state.action === "reject";
  const label = done ? "Approved · Verified" : rejected ? "Rejected" : last?.passed ? "Awaiting approval" : last ? "Blocked" : "Awaiting repair";
  status(label,done || (!rejected && last?.passed) ? "good" : rejected || last ? "bad" : "");
  add(node,"small","DuckDB · Reconciliation");
  add(node,"h2",last ? actions[last.plan] : "Choose a repair to test");
  const legend = add(node,"div","","legend");
  add(legend,"span","NYS surcharge");
  add(legend,"span","MTA zone fee");
  plot(node,"Source",expected,expected.total);
  if (last) {
    plot(node,"Repair",last.actual,expected.total);
    const checks = add(node,"div","","checks");
    const labels = {identity:"Row IDs",total:"Total",categories:"Fee split",per_trip:"Each trip"};
    for (const [key,ok] of Object.entries(last.checks)) {
      add(checks,"span",`${labels[key]} · ${ok ? "pass" : "fail"}`,ok?"good":"bad");
    }
    if (!last.passed) {
      add(node,"h3",last.delta ? `${money(Math.abs(last.delta))} missing despite all rows loading.` : "The total matches. The allocation is wrong.");
      const ex = last.example;
      add(node,"p",`Trip ${ex.row}: expected ${ex.expected.map(money).join(" + ")}, got ${ex.actual.map(money).join(" + ")}.`, "foot");
    }
  }
  if (done) {
    add(node,"h3","All four checks passed. Report approved.");
    const link = add(node,"a","Download audited CSV ↓","download");
    link.href = endpoint(state.key)+"/report.csv";
  } else if (rejected) {
    add(node,"p","Review closed. No report was released.");
  } else {
    add(node,"hr");
    const intro = last?.passed ? "All checks passed. Approve to allow CSV download." :
      last ? "Export is locked. Test another repair." : "Try dropping the new fee, then merging both charges. Can either report pass?";
    add(node,"p",intro);
    const choices = add(node,"div","","choices");
    for (const action of state.choices) {
      const button = add(choices,"button",actions[action],action==="reject" ? "reject" : action==="approve" || action==="separate" ? "primary" : "");
      button.onclick = () => run("Resuming workflow…",async () => {
        const next = await request(endpoint(state.key)+"/decisions",{action,revision:state.revision});
        render(next);
      });
    }
  }
}

function render(incident) {
  state = incident;
  localStorage.setItem("rescue",state.key);
  $("setup").hidden = true;
  $("incident").hidden = false;
  const expected = state.change.expected;
  const last = state.history.at(-1);
  $("ref").textContent = `${state.day} · Case ${state.key.slice(0,8)}`;
  $("progress").textContent = state.choices.length ? "LangGraph · Checkpoint saved" : "LangGraph · Complete";
  cards($("summary"),[
    ["Source trips",number(expected.rows),"2025 vs. 2023 schema"],
    ["Source charges",money(expected.total),`${money(expected.zone)} in MTA fees`],
    last ? ["Mismatched trips",number(last.mismatches),`${money(last.delta)} total variance`] :
      ["At risk",money(expected.zone),`${number(state.change.affected)} nonzero MTA charges`]
  ]);
  workspace(last);
  evidence($("finding"),state.finding);
  $("privacy").textContent = state.live && settings.live ? "Groq receives this question and excerpts. No private data." : "Local search · Matching excerpts only.";
  const history = $("history");
  history.replaceChildren();
  add(history,"small","Incident history");
  add(history,"p","Legacy load stopped · 2 additional fields. Retrieved 2025 definitions.");
  state.history.forEach((item,i)=>{
    const row = add(history,"div","","line entry");
    add(row,"strong",`${i+1}. ${actions[item.plan]}`);
    add(row,"span",`${number(item.mismatches)} mismatches · ${item.passed ? "Passed" : "Blocked"}`,"pill "+(item.passed?"good":"bad"));
  });
  if (state.released) add(history,"p","Approved "+new Date(state.released).toLocaleString());
  add(history,"p","Source SHA-256 · "+state.change.hash.slice(0,16)+"…","foot");
}

$("reset").onclick = () => {localStorage.removeItem("rescue");location.reload();};
$("sample").oninput = () => preview().catch(err=>error(err.message));
$("sample").onsubmit = event => {
  event.preventDefault();
  run("Retrieving evidence…",async()=>render(await request("/api/incidents",sample())));
};
$("ask").onsubmit = event => {
  event.preventDefault();
  run("Checking definitions…",async()=>{
    const result = await request("/api/ask",{question:$("query").value,live:state.live});
    evidence($("answer"),result);
    workspace(state.history.at(-1));
  });
};
run("Loading source…",async()=>{
  settings = await request("/api/config");
  settings.dates.forEach(day=>add($("date"),"option",day));
  $("live").checked = settings.live;
  $("mode").textContent = settings.live ? "Use Groq + LangChain" : "Local LangChain retrieval";
  const key = localStorage.getItem("rescue");
  if (key) {
    try {
      render(await request(endpoint(key)));
      return;
    } catch (err) {
      error(`${err.message} Start a new case below or reload to retry.`);
    }
  }
  await preview();
});
