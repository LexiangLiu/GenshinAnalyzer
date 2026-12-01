"use strict";

const element = (id) => document.getElementById(id);
const fields = ["query", "day", "region", "purpose"].map(element);
const [query, day, region, purpose] = fields;
const results = element("results");
const status = element("result-status");
const locale = "zh-CN";
const favoritesOnly = element("favorites-only");
const share = element("calendar-share");
const shareUrl = element("calendar-share-url");
const feedback = element("calendar-feedback");
const favoritesKey = "genshin-analyzer.calendar.favorites";
let favoriteIds = readFavorites();

function readFavorites() {
  try {
    const saved = JSON.parse(localStorage.getItem(favoritesKey));
    return new Set(Array.isArray(saved) ? saved.filter((id) => typeof id === "string") : []);
  } catch {
    return new Set();
  }
}

function filterLink(url) {
  for (const field of fields) {
    const value = field.value.trim();
    if (value) url.searchParams.set(field.id, value);
    else url.searchParams.delete(field.id);
  }
  return url;
}

async function copyFilters() {
  const url = filterLink(new URL(location.pathname, location.origin)).href;
  try {
    await navigator.clipboard.writeText(url);
    shareUrl.hidden = true;
    feedback.textContent = "已复制筛选链接。收藏保留在此浏览器。";
  } catch {
    shareUrl.value = url;
    shareUrl.hidden = false;
    shareUrl.focus();
    shareUrl.select();
    feedback.textContent = "可复制下方链接。收藏保留在此浏览器。";
  }
}

function favoriteButton(row, rerender) {
  const button = document.createElement("button");
  const id = String(row.resource_id);
  button.type = "button";
  button.className = "favorite-button";
  button.setAttribute("aria-label", "收藏 " + row.name);
  const update = () => {
    const saved = favoriteIds.has(id);
    button.textContent = saved ? "★" : "☆";
    button.title = saved ? "取消收藏" : "收藏";
    button.setAttribute("aria-pressed", String(saved));
  };
  update();
  button.addEventListener("click", () => {
    const saved = favoriteIds.has(id);
    if (saved) favoriteIds.delete(id);
    else favoriteIds.add(id);
    update();
    try {
      localStorage.setItem(favoritesKey, JSON.stringify([...favoriteIds]));
      feedback.textContent = saved ? "已取消收藏 " + row.name : "已收藏 " + row.name;
    } catch {
      feedback.textContent = "收藏已在当前页面更新。浏览器限制了持久保存。";
    }
    if (favoritesOnly.checked) {
      rerender();
      (results.querySelector(".favorite-button") || favoritesOnly).focus();
    }
  });
  return button;
}

function addOptions(control, values) {
  for (const value of values) control.add(new Option(value, value));
}

function appendDomain(parent, rows, rerender) {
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
    rarity.className = "rarity";
    rarity.textContent = row.rarity == null ? "" : `${row.rarity} 星`;
    item.append(name, rarity, favoriteButton(row, rerender));
    materials.append(item);
  }
  card.append(heading, summary, opening, materials);
  parent.append(card);
}

function render(materials) {
  const needle = query.value.trim().toLocaleLowerCase(locale);
  const filtered = materials.filter((row) => {
    const {schedule} = row;
    return (!favoritesOnly.checked || favoriteIds.has(String(row.resource_id)))
      && (!day.value || schedule.days.includes(day.value))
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
  for (const rows of groups.values()) appendDomain(cards, rows, () => render(materials));
  results.replaceChildren(cards);
  status.textContent = filtered.length ? `${filtered.length} 项素材 · ${groups.size} 个秘境关卡`
    : favoritesOnly.checked && !favoriteIds.size ? "还没有收藏素材。" : "当前条件下没有素材。";

  const url = filterLink(new URL(location.href));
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
      field.addEventListener(field === query ? "input" : "change", () => {
        shareUrl.hidden = true;
        feedback.textContent = "";
        render(materials);
      });
    }
    favoritesOnly.disabled = false;
    share.disabled = false;
    favoritesOnly.addEventListener("change", () => render(materials));
    share.addEventListener("click", copyFilters);
    window.addEventListener("storage", (event) => {
      if (event.key === favoritesKey || event.key === null) {
        favoriteIds = readFavorites();
        render(materials);
      }
    });
    element("provenance").textContent = `离线图鉴 ${version} · 开放日经素材与秘境奖励表核对。`;
    render(materials);
  } catch {
    status.textContent = "素材图鉴加载失败，请刷新页面后重试。";
  }
}

initialize();
