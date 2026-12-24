"use strict";
const $ = selector => document.querySelector(selector);
const section = $("section"), modal = $("dialog"), message = $("#message");
const entries = Object.entries, keys = Object.keys;
let world, sources, stocks, catalog, scenario, cards, records, current = 0, filter = "", busy = false;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  for (const child of children) node.append(child ?? "—");
  return node;
}
const row = (...items) => el("div", {className:"row"}, ...items);
const heading = text => el("h2", {}, text);
const note = text => el("p", {}, text);
function label(name, child) {
  child.setAttribute("aria-label", name);
  return el("label", {}, name, child);
}
const button = (text, onclick, className = "") => el("button", {onclick,className}, text);
const time = value => value ? new Date(value).toLocaleString("ru-RU") : "—";
const raw = data => el("pre", {}, JSON.stringify(data,null,2));
function select(options, initial) {
  const field = el("select");
  for (const option of options) {
    const [value, text] = Array.isArray(option) ? option : [option, option];
    field.add(new Option(text, value, false, value === initial));
  }
  return field;
}
function table(headers, rows) {
  if (!rows.length) return note("Нет записей");
  return el("div", {className:"table",tabIndex:0}, el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map(h => el("th", {}, h)))),
    el("tbody", {}, ...rows.map(values => el("tr", {}, ...values.map(v => el("td", {}, v)))))));
}
function tag(value) {
  if (value == null) return "—";
  const color = /^(2\d\d|active|ENABLED|SUCCEEDED|COMPLETED|synchronized)$/.test(value) ? "good" :
    /^(4\d\d|5\d\d|FAILED|REJECTED)$/.test(value) ? "bad" : "";
  return el("span", {className:"tag " + color}, String(value));
}
function dialog(title, ...nodes) {
  modal.replaceChildren(row(el("h2",{id:"modalTitle"},title),button("Закрыть",()=>modal.close())),
    ...nodes, el("div",{role:"alert"}));
  modal.showModal();
}
async function api(target, action, body = {}, confirmed = false) {
  const response = await fetch("/command", {method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({target, action, body, confirmed})});
  if (!response.ok) throw Error(({401:"Нет доступа",403:"Действие запрещено",404:"Источник не найден",
    409:"Версия изменилась. Обновите данные и проверьте запись",400:"Проверьте поля и настройки источника"})[response.status]
    || "Ответ не получен. Проверьте запись перед повтором");
  return response.json();
}
async function run(work) {
  if (busy) return;
  busy = true;
  $("main").inert = $("aside").inert = true;
  message.textContent = "Загрузка…";
  if (modal.open) $("dialog [role=alert]").textContent = "Отправка…";
  try {
    await work();
    message.textContent = "";
  } catch (error) {
    (modal.open ? $("dialog [role=alert]") : message).textContent = error.message;
  } finally {
    busy = $("main").inert = $("aside").inert = false;
  }
}
function mutate(prompt, target, action, body, after) {
  if (busy || !confirm(prompt)) return;
  run(async () => {
    await api(target, action, body, true);
    modal.close();
    if (after) after();
    await load();
  });
}
function returned(record) {
  const r = record.result ?? record.projection ?? {};
  let data;
  try { data = JSON.parse(r.items); } catch { data = null; }
  return {status:r.status ?? data?.state, outcome:r.outcome ?? data?.outcome,
    workflow:r.workflow ?? r.workflowId ?? data?.workflow,
    items:r.itemOutcomes ?? data?.item_outcomes ?? data ?? {}};
}
const vendor = s => ({Dynamics:"Dynamics 365",Jira:"Jira Cloud"})[s.provider] ?? s.provider;
const nameOf = s => vendor(s) + " · " + s.name;
const sourceOptions = () => sources.map(s=>[s.name,nameOf(s)]);
async function load() {
  const data = await api("world","evidence");
  const list = await Promise.all(data.sources.map(async name => ({name,...await api("source/"+name,"evidence")})));
  const partitions = await Promise.all(data.partitions.map(async name => ({name,...await api("stock/"+name,"browse")})));
  catalog = (await api("world","catalog")).catalog;
  world = data;
  sources = list;
  stocks = partitions;
  scenario = world.scenario;
  cards = scenario.current.cards;
  records = list.flatMap(source => {
    const latest = new Map(source.history.map(v=>[v.id,v]));
    return [...latest.values()].filter(v=>v.ticket).map(v=>({...v,source}));
  }).sort((a,b)=>Date.parse(b.modified)-Date.parse(a.modified));
  render(current);
}
function requestTable(items) {
  return table(["Заявка","Источник","Изменена","Клиент","Класс","SIM","Статус источника","Ответ TelOps"],
    items.map(v=>[button(v.ticket.reference || v.id,()=>details(v),"link"),v.source.name,time(v.modified),
      v.ticket.customerReference,v.ticket.classification,v.ticket.items?.length,v.ticket.status,tag(returned(v).status)]));
}
function details(v) {
  const s = v.source, history = s.history.filter(x=>x.id===v.id), result = returned(v);
  dialog("Заявка " + (v.ticket.reference || v.id),
    note(nameOf(s)+" / "+s.objectKind+" / "+v.id),
    note("Создана "+time(v.created)+" · Изменена "+time(v.modified)+" · Исходный статус "+(history[0].ticket?.status??"—")),
    note("Клиент "+(v.ticket.customerReference??"—")+" · Класс "+(v.ticket.classification??"—")),
    row("Ответ TelOps",tag(result.status),tag(result.outcome),result.workflow),
    table(["ICCID","Запрошенный тариф","Ответ по SIM"],(v.ticket.items??[]).map(i=>
      [i.iccid,i.tariff,tag(result.items[i.iccid])])),
    v.result || v.projection ? el("details",{},el("summary",{},"Данные ответа"),raw(v.result??v.projection))
      : button("Изменить заявку",()=>compose(v)),
    heading("История источника"),
    table(["Версия","Изменена","Статус","Ответ","Поля"],history.map(x=>[x.revision,time(x.modified),x.ticket?.status,
      tag(returned(x).status),el("details",{},el("summary",{},"Снимок"),raw(x.ticket))])),
    attempts(s.attempts.filter(x=>x.id===v.id)));
}
function requests() {
  const source = select([["","Все источники"],...sourceOptions()],filter);
  const search = el("input",{type:"search",placeholder:"Номер, клиент, ICCID"});
  const list = el("div");
  function show() {
    filter = source.value;
    list.replaceChildren(requestTable(records.filter(v=>(!filter || filter===v.source.name) &&
      (v.id+JSON.stringify(v.ticket)).toLowerCase().includes(search.value.toLowerCase()))));
  }
  source.onchange = search.oninput = show;
  show();
  section.append(row(label("Источник",source),label("Поиск",search)),list);
}

const templates = [["auto","Автоматическое согласование"],["human","Ручное согласование"],
  ["multi","Несколько SIM"],["partial","Частичное выполнение"],["active","Уже активна"],
  ["invalid","Некорректная заявка"],["correct","Исправление"]];
function compose(existing, preset = "auto") {
  const old = existing?.ticket;
  const source = select(sourceOptions(),existing?.source.name ?? filter);
  const template = select(existing ? [["original","Исходные поля"],...templates] : templates,existing?"original":preset);
  const customer = select(keys(scenario.customers));
  const kind = select(["standard","exceptional","bulk"]);
  const lines = el("div"), hint = note("");
  const ref = old?.reference ?? "ACT-"+Date.now();
  const id = existing?.id ?? crypto.randomUUID();
  const issue = existing?.id ?? String(Date.now())+String(crypto.getRandomValues(new Uint16Array(1))[0]).padStart(5,"0");
  const selected = () => sources.find(s=>s.name===source.value);
  const identity = () => selected().provider==="Jira" ? issue : id;
  source.disabled = !!existing;
  function line(iccid, tariff) {
    const card = select([...new Set([iccid,...keys(cards)].filter(Boolean))].map(k=>
      [k,k+" · "+(cards[k]?.status??"нет данных")]),iccid);
    const plan = select([["","По умолчанию"],...new Set([...keys(scenario.plans),tariff].filter(Boolean))],tariff);
    const item = row(label("ICCID",card),label("Тариф",plan),button("Убрать",()=>item.remove()));
    lines.append(item);
  }
  function fill() {
    const jira = selected().name==="jira";
    const [classification, suffixes] = ({
      auto:jira?["bulk",["0144"]]:["standard",["0102"]],
      human:jira?["standard",["0151"]]:["exceptional",["0110"]],
      multi:["bulk",["0128","0136"]],partial:["bulk",["0011","0029","0037"]],
      active:[jira?"bulk":"standard",["0078"]],invalid:["standard",["bad"]],
      correct:["standard",["0011"]],original:[old?.classification??"standard",[]]
    })[template.value];
    kind.value = classification;
    customer.value = old?.customerReference ?? "demo-a";
    lines.replaceChildren();
    if (template.value==="original") {
      for (const i of old.items??[]) line(i.iccid,i.tariff);
    } else for (const suffix of suffixes)
      line(suffix==="bad" ? suffix : "890000000000000"+suffix,suffix==="0029"?"plus":"basic");
    hint.textContent = "ID "+identity()+". Решение принимает TelOps по действующей политике." +
      (template.value==="partial"?" Сначала задайте однократный отказ активации для SIM …0029 в разделе «Сбои».":"");
  }
  template.onchange = source.onchange = fill;
  fill();
  function save() {
    const items = [...lines.children].map(node=>{
      const [sim,plan] = node.querySelectorAll("select");
      return {iccid:sim.value,tariff:plan.value||undefined};
    });
    if (!customer.value || !kind.value || !items.length || items.length>100 ||
        new Set(items.map(i=>i.iccid)).size!==items.length)
      return $("dialog [role=alert]").textContent="Выберите клиента, класс и от 1 до 100 разных SIM.";
    const ticket = {title:"Activation",status:"open",...old,reference:ref,marker:selected().marker,
      classification:kind.value,customerReference:customer.value,items,expectedCount:items.length};
    mutate("Отправить "+ref+" в "+nameOf(selected())+"?", "source/"+source.value,"edit",
      {ticket,id:identity(),expectedRevision:existing?.revision??0},()=>{filter=source.value;current=1;});
  }
  dialog(existing?"Изменение "+ref:"Новая заявка",row(label("Источник",source),label("Шаблон",template)),
    hint,row(label("Клиент",customer),label("Класс",kind)),lines,
    row(button("＋ Добавить SIM",()=>line(keys(cards).find(k=>![...lines.querySelectorAll("select")].some(n=>n.value===k)))),
      button("Отправить",save,"primary")));
}
function inventory() {
  const target = select([["","Активация · CRM и оператор"],...stocks.map(s=>[s.name,s.system+" · "+s.name])]);
  const search = el("input",{type:"search",maxLength:128,placeholder:"ICCID или ID строки"});
  const status = select([["","Все состояния"],"active","inactive"]);
  const list = el("div");
  function show(offset=0) {
    const name = target.value;
    status.disabled = !!name;
    if (!name) {
      const rows = entries(cards).filter(([id,c])=>(!status.value||status.value===c.status) &&
        (id+" "+c.customerReference).includes(search.value));
      list.replaceChildren(table(["ICCID","Клиент","Состояние","Тариф","Категория","Допуск"],rows.map(([id,c])=>
        [id,c.customerReference,tag(c.status),c.tariff,scenario.categories[id],
          button(c.eligible?"Разрешён":"Запрещён",()=>mutate("Изменить допуск "+id+"?", "world","eligibility",
            {iccid:id,eligible:!c.eligible}),"link")])));
      return;
    }
    run(async()=>{
      const data = await api("stock/"+name,"browse",{offset,search:search.value});
      function edit(r) {
        const action = select([["Assign","Назначение"],["Reassign","Переназначение"],["Suspend","Приостановка"],
          ["Reactivate","Возобновление"],["Tariff","Тариф"],["Provider","Провайдер"],["Geography","Регион"]]);
        dialog(r.iccid,row(label("Событие источника",action),button("Применить",()=>mutate(
          "Изменить "+name+" / "+r.recordId+"?", "stock/"+name,"edit",
          {index:Number(r.recordId.slice(4)),expectedCut:data.cut,action:action.value}))),raw(r));
      }
      list.replaceChildren(note("Наблюдения одного источника · "+data.system+" · версия "+data.cut+" · найдено "+data.total),
        table(["ICCID","Клиент","Провайдер","Тариф","Сервис","Регион","Организация","Отдел","Изменена"],
          data.rows.map(r=>[button(r.iccid,()=>edit(r),"link"),r.customerRef,r.serviceProviderRef,r.tariffRef,
            tag(r.service),r.geography?.[0]?.region,r.organizationRef,r.departmentRef,time(r.modifiedAt)])),
        row(offset?button("Назад",()=>show(offset-100)):"",data.total>offset+100?button("Далее",()=>show(offset+100)):""));
    });
  }
  target.onchange = status.onchange = ()=>{list.replaceChildren();show();};
  search.onkeydown = e=>{if(e.key==="Enter")show();};
  section.append(row(label("Наблюдение",target),label("Состояние",status),label("Поиск",search),button("Найти",()=>show())),list);
  show();
}
function scenarios() {
  section.append(note("Набор активации · "+(scenario.selection.dataset??"базовый")+" / "+(scenario.selection.scenario??"без сценария")),
    table(["Источник","Тип","Записей","Версия области"],stocks.map(s=>[s.name,s.system,s.total,s.scopeRevision])),
    heading("Подготовить заявку"),row(...templates.map(([key,title])=>button(title,()=>compose(null,key)))),
    note("Для исправления существующей записи откройте её в заявках и выберите «Изменить заявку»."),
    heading("Каталог симулятора"),
    table(["Сценарий","Клиент","ICCID","Тарифы"],entries(catalog.scenarios).map(([name,s])=>
      [name,s.customerReference,s.iccids.join(", "),s.tariffs.join(", ")])));
}
function organizations() {
  section.append(table(["Клиент","Организация","SIM в CRM"],entries(scenario.customers).map(([k,v])=>
    [k,v,Object.values(cards).filter(c=>c.customerReference===k).length])));
}
function tariffs() {
  section.append(heading("Тарифы активации"),table(["Код","Доступен","Клиенты"],entries(scenario.plans).map(([k,v])=>
    [k,v.valid?"Да":"Нет",v.customers.join(", ")])),heading("Провайдеры по наблюдениям"),
    note("Первые 100 записей каждого источника. Все наблюдения доступны в разделе SIM-карт."),
    table(["Источник","Провайдер","Тарифы"],stocks.flatMap(s=>entries(Object.groupBy(
      s.rows.filter(r=>r.serviceProviderRef),r=>r.serviceProviderRef)).map(([k,v])=>
      [s.name,k,[...new Set(v.map(r=>r.tariffRef))].join(", ")]))));
}

function queues() {
  const rules = [];
  for (const s of sources) for (const [operation,steps] of entries(s.faults))
    if (steps.length) rules.push(["source/"+s.name,operation,steps,{operation,steps:[]}]);
  for (const s of stocks) if (s.faults.length)
    rules.push(["stock/"+s.name,"Чтение",s.faults,{steps:[]}]);
  for (const r of scenario.current.faults)
    rules.push(["world",r.action+" / "+r.target,[r],{...r,remaining:0}]);
  return rules;
}
function faults() {
  const target = select([...sources.map(s=>["source/"+s.name,nameOf(s)]),
    ...stocks.map(s=>["stock/"+s.name,s.name]),["world","Активация и биллинг"]]);
  const options = row();
  function configure() {
    const key = target.value, stock = key.startsWith("stock/"), local = key==="world";
    const source = sources.find(s=>"source/"+s.name===key);
    const operation = select(stock?["Чтение"]:local?[["Activate","Активация"],["Synchronize","Биллинг"]]:
      [["Discover","Обнаружение"],["Get","Чтение"],...(source.destination==="ReadOnly"?[]:[[source.destination,"Доставка результата"]])]);
    const sim = select(keys(cards),"8900000000000000029");
    const count = el("input",{type:"number",min:1,max:100,value:1});
    const group = row();
    function modes() {
      const mode = select([[stock?"Outage":"Unavailable","Недоступность"],[stock?"Throttle":"RateLimit","Ограничение частоты"],
        ...(stock?[["Lost","Потеря ответа"],["Malformed","Повреждённый ответ"]]:
          local?[["Reject","Отказ"],["LostResponse","Потеря ответа"]]:
          [["ServerError","Ошибка сервера"],...(["Direct","Callback"].includes(operation.value)?
            [["LostResponse","Потеря ответа"],["ConcurrentEdit","Конфликт версий"],["Reject","Отклонение доставки"]]:
            [["Malformed","Повреждённый ответ"]])])]);
      group.replaceChildren(label("Сбой",mode),label("Попыток",count),button("Применить сбой",()=>{
        if (!count.reportValidity() || !count.value) return;
        const remaining = Number(count.value);
        const body = stock?{steps:Array(remaining).fill(mode.value)}:local?
          {action:operation.value,target:sim.value,mode:mode.value,remaining}:
          {operation:operation.value,steps:[{mode:mode.value,remaining}]};
        mutate("Заменить правило для "+key+" / "+operation.value+"?",key,"fault",body);
      },"primary"));
    }
    operation.onchange = modes;
    modes();
    options.replaceChildren(label("Операция",operation),local?label("ICCID",sim):"",group);
  }
  target.onchange = configure;
  configure();
  section.append(row(label("Источник",target)),options,heading("Действующие правила"),
    table(["Источник","Операция","Сбой × остаток","Управление"],queues().map(([key,op,steps,body])=>
      [key,op,steps.map(s=>s.mode?s.mode+" × "+(s.remaining??"∞"):s).join(", "),
        button("Восстановить",()=>mutate("Снять сбои "+key+" / "+op+"?",key,"fault",body))])));
}
function attempts(items) {
  return table(["Наблюдение","Операция","ID","HTTP","Результат","Сбой","Квитанция"],
    items.slice().reverse().map(a=>[time(a.at),a.operation,a.id,tag(a.httpStatus),a.result,a.fault,
      a.receipt?JSON.stringify(a.receipt):null]));
}
function effects() {
  section.append(heading("Активация и биллинг"),table(["Операция / ICCID","Попытки","Эффекты","Сверх одного"],
    entries(world.counters).filter(([k])=>/^(Activate|Synchronize)\//.test(k)).map(([k,c])=>
      [k,c.attempts,c.effects,Math.max(0,c.effects-1)])),
    table(["ID операции","ICCID","Попытки","Состояние"],world.operations.map(o=>[o.id,o.iccid,o.attempts,tag(o.status)])),
    heading("Применённые сбои"),table(["Операция","Количество"],entries(scenario.appliedFaults)));
  for (const s of sources)
    section.append(heading(nameOf(s)),note("Принято записей · "+s.acceptedWrites+"　Изменений · "+s.effects),
      attempts(s.attempts));
}
const paths = ["M3 11L12 3L21 11V21H15V14H9V21H3Z","M8 5H4V22H20V5H16M8 3H16V7H8ZM8 12H16M8 17H16",
  "M4 3H15L20 8V21H4ZM8 10H16V17H8ZM12 10V17","M2 21H22M5 21V6L14 2V21M14 9H20V21M9 10V12M9 15V17",
  "M2 7L12 2L22 7L12 12ZM2 12L12 17L22 12M2 17L12 22L22 17",
  "M9 2H15V8H9ZM12 8V12M5 16V12H19V16M2 16H8V22H2ZM16 16H22V22H16Z",
  "M12 2L23 21H1ZM12 9V14M12 17V18","M2 12H7L10 3L14 21L17 12H22"];
function icon(i,size=22) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("width",size);
  svg.setAttribute("height",size);
  svg.setAttribute("viewBox","0 0 24 24");
  // Only constant icon geometry, never source fields.
  svg.innerHTML = '<path fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" d="'+paths[i]+'"/>';
  return svg;
}
function overview() {
  const metric = (i,text,value)=>el("div",{className:"metric"},icon(i,30),el("div",{},text,el("strong",{},String(value))));
  section.append(el("div",{className:"metrics"},metric(1,"Заявок",records.length),
    metric(2,"Активных SIM",Object.values(cards).filter(c=>c.status==="active").length),
    metric(3,"Организаций",keys(scenario.customers).length),metric(6,"Правил сбоев",queues().length)),
    heading("Источники заявок"),table(["Источник","Заявок","Изменений","Последнее наблюдение","HTTP"],sources.map(s=>{
      const a=s.attempts.at(-1);
      return [nameOf(s),records.filter(v=>v.source===s).length,s.effects,time(a?.at),tag(a?.httpStatus)];
    })),heading("Последние заявки"),requestTable(records.slice(0,6)));
}
const screens = [["Обзор",overview],["Заявки",requests],["SIM-карты",inventory],["Организации",organizations],
  ["Тарифы",tariffs],["Сценарии",scenarios],["Сбои",faults],["Эффекты",effects]];
function render(index) {
  current = index;
  $("h1").textContent = screens[index][0];
  [...$("nav").children].forEach((node,i)=>i===index?node.setAttribute("aria-current","page"):node.removeAttribute("aria-current"));
  section.replaceChildren();
  screens[index][1]();
}
screens.forEach(([title],i)=>{
  const link = button(title,()=>world&&render(i));
  link.prepend(icon(i));
  $("nav").append(link);
});
$("#create").onclick = ()=>world&&compose();
$("#refresh").onclick = ()=>run(load);
run(load);
