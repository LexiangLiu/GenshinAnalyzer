"use strict";

const element = (id) => document.getElementById(id);
const fields = ["query", "day", "region", "purpose"].map(element);
const [query, day, region, purpose] = fields;
const results = element("results");
const status = element("result-status");
const locale = "zh-CN";

function addOptions(control, values) {
  for (const value of values) control.add(new Option(value, value));
}

function appendDomain(parent, rows) {
  const {schedule, type} = rows[0];
  const card = document.createElement("article");
  card.className = "domain";
  const heading = document.createElement("h2");
  heading.textContent = schedule.entrance || schedule.stage;
  const summary = document.createElement("p");
  summary.className = "meta";
  summary.textContent = [schedule.region, schedule.entrance ? schedule.stage : null, type].filter(Boolean).join(" · ");
  const opening = document.createElement("p");
  opening.className = "days";
  opening.textContent = schedule.days.join("、");
  const materials = document.createElement("ul");
  for (const row of rows) {
    const item = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = row.name;
    const rarity = document.createElement("span");
    rarity.textContent = row.rarity == null ? "" : `${row.rarity} 星`;
    item.append(name, rarity);
    materials.append(item);
  }
  card.append(heading, summary, opening, materials);
  parent.append(card);
}

function render(materials) {
  const needle = query.value.trim().toLocaleLowerCase(locale);
  const filtered = materials.filter((row) => {
    const {schedule} = row;
    return (!day.value || schedule.days.includes(day.value))
      && (!region.value || schedule.region === region.value)
      && (!purpose.value || row.type === purpose.value)
      && (!needle || [row.name, row.resource_id, schedule.stage, schedule.entrance, schedule.region]
        .some((value) => String(value || "").toLocaleLowerCase(locale).includes(needle)));
  });
  const groups = new Map();
  for (const row of filtered) {
    const key = row.schedule.domain_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  const cards = document.createDocumentFragment();
  for (const rows of groups.values()) appendDomain(cards, rows);
  results.replaceChildren(cards);
  status.textContent = filtered.length ? `${filtered.length} 项素材 · ${groups.size} 个秘境关卡`
    : "当前条件下没有素材。";

  const url = new URL(location.href);
  for (const field of fields) {
    const value = field.value.trim();
    if (value) url.searchParams.set(field.id, value);
    else url.searchParams.delete(field.id);
  }
  if (url.href !== location.href) history.replaceState(null, "", url);
}

async function initialize() {
  try {
    const response = await fetch("materials.json");
    if (!response.ok) throw new Error("素材图鉴读取失败");
    const {game_version: version, materials, weekdays} = await response.json();
    const uniqueSorted = (values) => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, locale));
    addOptions(day, weekdays);
    addOptions(region, uniqueSorted(materials.map((row) => row.schedule.region)));
    addOptions(purpose, uniqueSorted(materials.map((row) => row.type)));
    const params = new URLSearchParams(location.search);
    for (const field of fields) {
      const value = params.get(field.id);
      if (value && (field === query || [...field.options].some((option) => option.value === value))) {
        field.value = field === query ? value.slice(0, field.maxLength) : value;
      }
      field.disabled = false;
      field.addEventListener(field === query ? "input" : "change", () => render(materials));
    }
    element("provenance").textContent = `离线图鉴 ${version} · 开放日经素材与秘境奖励表核对。`;
    render(materials);
  } catch {
    status.textContent = "素材图鉴加载失败，请刷新页面后重试。";
  }
}

initialize();
