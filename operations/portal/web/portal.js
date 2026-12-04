"use strict";

import {loadServices, readHealth} from "./status.js";

let entries = [];
const categories = { all:"すべてのアプリ", automation:"自動化", observe:"監視・調査", data:"業務・時系列データ" };
let states = {};
let ports = {};
let category = "all";
let failuresOnly = false;
const tools = document.querySelector("#tools");
const search = document.querySelector("#search");

function node(tag, value, cls) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (cls) element.className = cls;
  return element;
}

function render() {
  const query = search.value.trim().toLowerCase();
  const shown = entries.filter((entry) =>
    (category === "all" || entry.category === category)
    && (!failuresOnly || states[entry.id] === false)
    && Object.values(entry).join(" ").toLowerCase().includes(query));
  document.querySelector("#failures").disabled =
    !Object.values(states).some((state) => state === false) && !failuresOnly;
  tools.replaceChildren();
  document.querySelector("#selected").textContent = categories[category] + " · " + shown.length + "件";
  document.querySelector("#empty").hidden = shown.length > 0;
  for (const {id, title, role, description, path} of shown) {
    const tile = node("article", "", "tile");
    const header = node("header");
    const heading = node("div");
    heading.append(node("h3", title), node("div", role, "role"));
    const state = states[id];
    const label = state === true ? "✓ 応答あり" : state === false ? "× 応答なし" : "確認中";
    header.append(heading, node("span", label, "status " + (state === true ? "ok" : state === false ? "fail" : "")));
    tile.append(header, node("p", description));
    const port = ports[id];
    if (path && state === true && Number.isInteger(port) && port > 0 && port <= 65535) {
      const endpoint = new URL(path, location.origin);
      // 設定したパスがホストを変えないことを、URLの解釈後にも確認する。
      if (endpoint.origin !== location.origin) {
        tools.append(tile);
        continue;
      }
      endpoint.port = port;
      const link = node("a", "開く");
      link.href = endpoint.href;
      link.setAttribute("aria-label", title + "を開く");
      tile.append(link);
    }
    tools.append(tile);
  }
}

async function refresh() {
  const control = document.querySelector("#refresh");
  control.disabled = true;
  try {
    const config = await loadServices();
    entries = config.services;
    ports = config.ports;
    document.querySelector("#connection-error").hidden = true;
    states = await readHealth(entries);
    document.querySelector("#summary").textContent = Object.values(states).filter(Boolean).length + " / " + entries.length + " 応答あり";
    document.querySelector("#checked").textContent = "確認 " + new Intl.DateTimeFormat("ja-JP", {timeStyle:"medium"}).format(new Date());
  } catch {
    entries = [];
    states = {};
    ports = {};
    document.querySelector("#connection-error").hidden = false;
    document.querySelector("#summary").textContent = "状態を取得できません";
    document.querySelector("#checked").textContent = "更新で再試行できます";
  } finally {
    control.disabled = false;
    render();
  }
}

for (const button of document.querySelectorAll("[data-category]")) {
  button.setAttribute("aria-pressed", String(button.dataset.category === category));
  button.addEventListener("click", () => {
    category = button.dataset.category;
    for (const item of document.querySelectorAll("[data-category]")) {
      item.setAttribute("aria-pressed", String(item.dataset.category === category));
    }
    render();
  });
}
search.addEventListener("input", render);
const failureFilter = document.querySelector("#failures");
failureFilter.addEventListener("click", () => {
  failuresOnly = !failuresOnly;
  failureFilter.setAttribute("aria-pressed", String(failuresOnly));
  render();
});
document.querySelector("#refresh").addEventListener("click", refresh);
render();
refresh();
