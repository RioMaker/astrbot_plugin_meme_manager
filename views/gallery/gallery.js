const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const selected = new Set();
let library, listing, scope, category = null, page = 1, batch = false;
let version = 0, debounce, toastTimer, busy = false, modal, queue = [];
const text = (id, value) => { $(id).textContent = value; };
const show = (id, visible) => { $(id).hidden = !visible; };
const el = (tag, content) => {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  return node;
};
function button(label, click) {
  const node = el("button", label);
  node.type = "button";
  node.onclick = click;
  return node;
}
function size(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return Math.ceil(n / 1024) + " KiB";
  return +(n / 1048576).toFixed(1) + " MiB";
}
function toast(message) {
  clearTimeout(toastTimer);
  text("toast", message);
  show("toast", true);
  toastTimer = setTimeout(() => show("toast", false), 3800);
}
function fail(error) {
  text("error", error.message || String(error));
  show("error", true);
}
function setTheme(context) {
  document.documentElement.dataset.theme = context.isDark ? "dark" : "light";
}
function setBatch(value) {
  batch = value;
  selected.clear();
  $("select").querySelector("span").textContent = batch ? "取消管理" : "批量管理";
  $("grid").classList.toggle("batch", batch);
  show("actions", batch);
  updateSelection();
}
function updateSelection() {
  for (const card of $("grid").querySelectorAll(".card")) {
    if (batch) card.setAttribute("aria-pressed", selected.has(Number(card.dataset.id)));
    else card.removeAttribute("aria-pressed");
  }
  text("selected", "已选 " + selected.size + " 张");
  $("all").checked = selected.size > 0 && selected.size === listing?.items.length;
  $("all").indeterminate = selected.size > 0 && !$("all").checked;
  $("organize").disabled = $("move").disabled = $("remove").disabled = !selected.size;
}
function clearFilters() {
  category = null;
  $("keyword").value = "";
  page = 1;
}
function changeFilter(name) {
  category = name;
  page = 1;
  load();
}
function sharedAccess() {
  const ai = library.aiEnabled
    ? (library.globalPrivateAI ? "开启 AI 聊天的群聊和私聊可由 AI 选图" : "开启 AI 聊天的群可由 AI 选图，私聊不共享")
    : "AI 发图已关闭";
  const manual = library.globalGroupCommands ? "开启 AI 聊天的群也可用指令查找和发送" : "群聊指令不显示共享图";
  return ai + "。" + manual + "。";
}
function render() {
  const { items, categories, total, pages, used } = listing;
  show("access", !listing.chat);
  text("access", listing.shared ? sharedAccess() + "每张图只存一份。" :
    "本库仅后台可见。可在「批量管理」中将选中的图片移入全局共享图库。");
  show("move", !!listing.moveTarget);
  text("move", listing.shared ? "移回管理图库" : "移入全局共享图库");
  const count = categories.reduce((n, group) => n + group.count, 0);
  const filters = [{ name: null, count }, ...categories];
  $("categories").replaceChildren(...filters.map(group => {
    const node = button(group.name === null ? "全部" : group.name || "未分类",
                        () => changeFilter(group.name));
    node.append(el("small", group.count));
    node.setAttribute("aria-pressed", category === group.name);
    return node;
  }));
  show("categories", count > 0);
  $("grid").replaceChildren(...items.map(item => {
    const card = $("item").content.firstElementChild.cloneNode(true);
    const open = card.querySelector(".card");
    open.dataset.id = item.id;
    open.title = item.label;
    card.querySelector("img").src = item.thumbnail;
    card.querySelector("strong").textContent = item.label;
    card.querySelector(".num").textContent = "#" + item.id;
    const badge = card.querySelector(".badge");
    badge.textContent = item.category || "未分类";
    badge.classList.toggle("none", !item.category);
    open.onclick = () => {
      if (!batch) return openModal("preview", [item]);
      if (!selected.delete(item.id)) selected.add(item.id);
      updateSelection();
    };
    const remove = card.querySelector(".trash");
    remove.setAttribute("aria-label", "删除 " + item.label);
    remove.onclick = () => openModal("delete", [item]);
    return card;
  }));
  show("status", false);
  show("empty", !items.length);
  if (!items.length) {
    text("emptyTitle", count ? "没有匹配的表情包" : "上传第一张表情包");
    text("emptyHint", count ? "换个关键词或清除当前筛选。" :
      "把图片拖到这里，或从设备选择。支持 PNG、JPEG、GIF 和 WebP。");
    text("emptyAction", count ? "清除筛选" : "选择图片");
    $("emptyAction").onclick = () => {
      if (!count) return $("files").click();
      clearFilters();
      load();
    };
  }
  $("upload").disabled = $("keyword").disabled = $("scope").disabled = false;
  $("select").disabled = !items.length;
  document.querySelector("footer").hidden = false;
  text("stats", "当前图库 " + count + " / " + library.maxItems + " 张  ·  总容量 " +
       size(used) + " / " + size(library.maxTotal));
  show("pager", pages > 1);
  text("page", total + " 张 · " + page + " / " + pages);
  $("prev").disabled = page === 1;
  $("nextPage").disabled = page === pages;
  show("note", !listing.chat && !listing.shared);
}
async function load(refresh = false) {
  clearTimeout(debounce);
  const current = ++version;
  setBatch(false);
  $("select").disabled = $("upload").disabled = true;
  $("reload").disabled = refresh;
  try {
    if (refresh) {
      if (!bridge) throw new Error("请在 AstrBot 管理面板中打开「表情包管理」。");
      setTheme(await bridge.ready());
      if (current !== version) return;
      const next = await bridge.apiGet("index");
      if (current !== version) return;
      library = next;
      $("scope").replaceChildren(...next.scopes.map(s => new Option(s.name, s.key)));
      if (!next.scopes.some(s => s.key === scope)) {
        scope = next.scopes[0].key;
        clearFilters();
      }
      $("scope").value = scope;
    }
    const query = { scope, category, keyword: $("keyword").value.trim(), page };
    const data = await bridge.apiPost("listing", query);
    if (current !== version) return;
    if (category !== null && !data.categories.some(c => c.name === category)) {
      return changeFilter(null);
    }
    listing = data;
    page = listing.page;
    render();
  } catch (error) {
    if (current !== version) return;
    $("grid").replaceChildren();
    $("categories").replaceChildren();
    show("empty", false);
    show("note", false);
    show("access", false);
    document.querySelector("footer").hidden = true;
    text("status", error.message || "图库暂时无法读取。");
    $("status").append(button("重试", () => load(true)));
    show("status", true);
  } finally {
    if (current === version) $("reload").disabled = false;
  }
}

function populateCategories() {
  const names = ["", ...listing.categories.map(c => c.name).filter(Boolean)];
  $("suggestions").replaceChildren(...names.map(name => {
    const node = button(name || "未分类", () => {
      $("category").value = name;
      markCategory();
    });
    node.dataset.name = name;
    return node;
  }));
  markCategory();
}
function markCategory() {
  for (const btn of $("suggestions").children) {
    btn.setAttribute("aria-pressed", $("category").value.trim() === btn.dataset.name);
  }
}
function describePermission() {
  text("aiStatus", !library.aiEnabled ? "插件配置已关闭 AI 发图。这里的设置会保留。" :
    listing.shared ? ($("aiAllowed").checked ? sharedAccess() :
      "AI 不会检索或发送这张图。群员手动发送权限由插件配置单独控制。") :
    $("aiAllowed").checked ? "AI 可按名称、分类和场景选图。只向模型提供文字说明。" :
    "这张图仍可手动发送，AI 无法检索或发送。");
}
function renderQueue() {
  $("queue").replaceChildren(...queue.map(item => {
    const row = el("div");
    row.className = "entry";
    const img = el("img");
    img.src = item.src;
    img.alt = "";
    row.append(img);
    if (item.file) {
      const input = el("input");
      input.value = item.label;
      input.maxLength = 48;
      input.placeholder = "名称和标签";
      input.setAttribute("aria-label", "上传名称和标签");
      input.oninput = () => { item.label = input.value; };
      const remove = button("×", () => {
        queue = queue.filter(x => x !== item);
        URL.revokeObjectURL(item.src);
        if (queue.length) renderQueue();
        else $("dialog").close();
      });
      remove.className = "icon flat";
      remove.setAttribute("aria-label", "移除 " + item.label);
      row.append(input, remove);
    } else {
      const details = el("div", item.label);
      details.append(el("small", "#" + item.id + " · " + (item.category || "未分类")));
      row.append(details);
    }
    return row;
  }));
  if (modal.kind === "upload") text("confirm", "上传 " + queue.length + " 张");
}
function openModal(kind, items) {
  clearTimeout(debounce);
  const preview = kind === "preview", upload = kind === "upload", deleting = kind === "delete";
  const moving = kind === "move";
  const first = items[0];
  const request = { kind, scope, ids: items.map(i => i.id), moveTarget: listing.moveTarget };
  modal = request;
  if (!upload) queue = items.map(item => ({ ...item, src: item.thumbnail }));
  text("title", {preview:"预览与编辑", upload:"上传表情包", classify:"修改分类",
    move:listing.shared ? "移回管理图库" : "移入全局共享图库", delete:"删除表情包"}[kind]);
  text("destination", $("scope").selectedOptions[0].textContent +
    (upload ? " · 每张最多 " + size(library.maxBytes) : preview ? " · #" + first.id : " · " + items.length + " 张"));
  show("picture", preview);
  show("caption", preview);
  show("aiFields", preview && (listing.chat || listing.shared));
  show("queue", !preview);
  show("more", upload);
  show("discard", preview);
  show("warning", deleting || moving || (upload && listing.shared));
  show("classify", !deleting && !moving);
  show("error", false);
  text("warning", "确定删除以上 " + items.length + " 张表情包？删除后无法恢复。");
  if (moving) text("warning", listing.shared ? "移回后，群聊和私聊都无法再使用这些共享图。原编号和标签保留。" :
    "移入后保留原编号和标签。" + sharedAccess());
  if (upload && listing.shared) text("warning", "新图默认允许 AI 使用。" + sharedAccess());
  text("confirm", deleting ? "确认删除" : moving ? "确认移动" : "保存");
  $("confirm").className = deleting ? "danger" : "primary";
  $("label").value = preview ? first.label : "";
  $("category").value = preview ? first.category : category || "";
  populateCategories();
  if (!preview) renderQueue();
  if (!$("dialog").open) $("dialog").showModal();
  $("body").scrollTop = 0;
  if (deleting || moving) $("cancel").focus();
  if (preview) {
    $("aiAllowed").checked = first.aiAllowed;
    $("aiHint").value = first.aiHint || "";
    describePermission();
    $("original").src = first.thumbnail;
    $("original").alt = first.label;
    text("info", "正在读取原图…");
    bridge.apiPost("preview", { scope, id: first.id }).then(data => {
      if (request !== modal) return;
      $("original").src = data.src;
      text("info", data.format + " · " + data.width + " × " + data.height + " · " + size(first.size));
    }).catch(error => {
      if (request !== modal) return;
      text("info", "当前显示缩略图");
      fail(error);
    });
  }
}
function addFiles(files) {
  if (!files.length || busy || $("upload").disabled) return;
  const errors = [];
  for (const file of files) {
    if (queue.length >= 24) {
      errors.push("每批最多可上传 24 张。");
      break;
    }
    if (!["image/png", "image/jpeg", "image/webp", "image/gif"].includes(file.type) ||
        !file.size || file.size > library.maxBytes) {
      errors.push(file.name + " 的格式或大小不符合要求。");
      continue;
    }
    const label = file.name.replace(/\.[^.]+$/, "").slice(0,48);
    queue.push({file, label, src: URL.createObjectURL(file)});
  }
  if (!queue.length) return toast(errors[0]);
  if (!$("dialog").open) openModal("upload", []);
  else renderQueue();
  show("error", false);
  if (errors.length) fail(errors.slice(0,3).join("\n"));
}
function setBusy(value) {
  busy = value;
  $("form").querySelectorAll("button,input").forEach(node => { node.disabled = value; });
}
async function uploadFiles(target, name) {
  const segment = Array.from(new TextEncoder().encode(name),
    byte => byte.toString(16).padStart(2, "0")).join("") || "-";
  const errors = [], remaining = [];
  let created = 0, duplicates = 0;
  for (const [i,item] of queue.entries()) {
    text("confirm", "上传中 " + (i+1) + " / " + queue.length);
    try {
      const label = item.label.trim();
      if (!label || /[\\/]/.test(label)) throw new Error("请填写不含斜杠的名称。");
      const file = new File([item.file], label + "." + item.file.type.split("/")[1], {type:item.file.type});
      const result = await bridge.upload("upload/" + target + "/" + segment, file);
      if (result.created) created++;
      else duplicates++;
      URL.revokeObjectURL(item.src);
    } catch (error) {
      errors.push(item.label + " · " + (error.message || "上传失败"));
      remaining.push(item);
    }
  }
  queue = remaining;
  const message = "已上传 " + created + " 张" + (duplicates ? "，跳过重复 " + duplicates + " 张" : "");
  if (created) {
    clearFilters();
    await load();
  }
  if (errors.length) {
    renderQueue();
    fail(message + "\n" + errors.join("\n"));
    return;
  }
  $("dialog").close();
  toast(message);
}
// The Dashboard iframe can allow scripts while blocking native form submission.
$("form").onkeydown = event => {
  if (event.key === "Enter" && !event.isComposing && event.target.tagName === "INPUT") {
    event.preventDefault();
    $("confirm").click();
  }
};
$("confirm").onclick = async () => {
  if (busy || !modal) return;
  const {kind, scope:target, ids, moveTarget} = modal;
  const name = $("category").value.trim();
  const previous = $("confirm").textContent;
  setBusy(true);
  show("error", false);
  try {
    if (kind === "upload") return await uploadFiles(target, name);
    const deleting = kind === "delete";
    const body = {scope:target, ids};
    if (kind === "move") {
      await bridge.apiPost("move", {...body, target:moveTarget, confirmed:true});
      $("dialog").close();
      toast("已移动 " + ids.length + " 张，原编号保留");
      await load();
      return;
    }
    if (deleting) body.confirmed = true;
    else {
      body.category = name;
      if (kind === "preview") {
        body.label = $("label").value;
        if (!$("aiFields").hidden) {
          body.aiAllowed = $("aiAllowed").checked;
          body.aiHint = $("aiHint").value;
        }
      }
    }
    await bridge.apiPost(deleting ? "delete" : "update", body);
    $("dialog").close();
    toast(deleting ? "已删除 " + ids.length + " 张" : "已保存修改");
    await load();
  } catch (error) {
    fail(error);
    text("confirm", previous);
  } finally {
    setBusy(false);
  }
};
$("dialog").oncancel = event => { if (busy) event.preventDefault(); };
$("dialog").onclose = () => {
  for (const item of queue) if (item.file) URL.revokeObjectURL(item.src);
  queue = [];
  modal = null;
  $("original").removeAttribute("src");
  $("queue").replaceChildren();
};
$("dismiss").onclick = $("cancel").onclick = () => $("dialog").close();
$("discard").onclick = () => openModal("delete", queue);
$("category").oninput = markCategory;
$("aiAllowed").onchange = describePermission;
$("files").onchange = event => {
  addFiles(event.target.files);
  event.target.value = "";
};
$("more").onclick = $("upload").onclick = () => $("files").click();
$("reload").onclick = () => load(true);
$("scope").onchange = () => {
  show("toast", false);
  show("access", false);
  scope = $("scope").value;
  clearFilters();
  $("grid").replaceChildren();
  $("categories").replaceChildren();
  show("empty", false);
  text("status", "正在切换图库…");
  show("status", true);
  load();
};
$("keyword").oninput = () => {
  clearTimeout(debounce);
  page = 1;
  debounce = setTimeout(() => load(), 200);
};
$("prev").onclick = () => { page--; load(); };
$("nextPage").onclick = () => { page++; load(); };
$("select").onclick = () => setBatch(!batch);
$("all").onchange = () => {
  selected.clear();
  if ($("all").checked) listing.items.forEach(item => selected.add(item.id));
  updateSelection();
};
const chosen = () => listing.items.filter(item => selected.has(item.id));
$("organize").onclick = () => openModal("classify", chosen());
$("move").onclick = () => openModal("move", chosen());
$("remove").onclick = () => openModal("delete", chosen());

// Read the current form each time, including changes made from the plugin list.
const settingsDialog = $("settingsDialog");
const settingsNote = $("settingsNote").textContent;
const groups = [
  ["AI 发图", ["ai_enabled", "ai_cooldown_seconds"]],
  ["共享与权限", ["global_private_ai", "global_group_commands", "admin_only"]],
  ["图库容量", ["max_items", "max_image_mb", "max_total_mb"]]
];
let preferences, saving = false, settingsRequest = 0;
const controls = new Map();
function drawSettings() {
  const body = $("settingsBody");
  body.replaceChildren();
  controls.clear();
  for (const [title, keys] of groups) {
    body.append(el("h3", title));
    for (const key of keys) {
      const field = preferences.fields[key];
      const row = el("div");
      row.className = "setting";
      const label = el("label", field.description);
      const hint = el("p", field.hint);
      const input = el("input");
      input.id = label.htmlFor = "pref-" + key;
      hint.id = input.id + "-hint";
      input.setAttribute("aria-describedby", hint.id);
      if (field.type === "bool") {
        input.type = "checkbox";
        input.setAttribute("role", "switch");
        input.checked = preferences.values[key];
      } else {
        input.type = "number";
        input.inputMode = "numeric";
        input.required = true;
        input.min = field.min;
        input.max = field.max;
        input.step = 1;
        input.value = preferences.values[key];
      }
      controls.set(key, input);
      row.append(label, hint, input);
      body.append(row);
    }
  }
  body.scrollTop = 0;
}
function settingsError(error) {
  text("settingsError", error.message || String(error));
  show("settingsError", true);
}
function settingsValues() {
  return Object.fromEntries(Array.from(controls, ([key,input]) =>
    [key, input.type === "checkbox" ? input.checked : input.valueAsNumber]));
}
function updateSettingsButtons() {
  const changed = preferences && Object.entries(settingsValues()).some(
    ([key, value]) => value !== preferences.values[key]);
  $("settingsSave").disabled = saving || !changed;
  $("settingsReset").disabled = saving || !preferences;
  $("settingsClose").disabled = $("settingsCancel").disabled = saving;
  for (const input of controls.values()) input.disabled = saving;
  text("settingsSave", saving ? "保存中…" : "保存设置");
}
$("settingsOpen").onclick = async () => {
  const request = ++settingsRequest;
  preferences = null;
  controls.clear();
  text("settingsNote", settingsNote);
  show("settingsError", false);
  show("toast", false);
  text("settingsBody", "正在读取设置…");
  updateSettingsButtons();
  settingsDialog.showModal();
  try {
    if (!bridge) throw new Error("请在 AstrBot 管理面板中打开「表情包管理」。");
    const data = await bridge.apiGet("settings");
    if (request !== settingsRequest || !settingsDialog.open) return;
    preferences = data;
    drawSettings();
    updateSettingsButtons();
  } catch (error) {
    if (request !== settingsRequest || !settingsDialog.open) return;
    text("settingsBody", "");
    settingsError(error);
  }
};
$("settingsBody").oninput = () => {
  text("settingsNote", settingsNote);
  show("settingsError", false);
  updateSettingsButtons();
};
$("settingsReset").onclick = () => {
  for (const [key,input] of controls) {
    const value = preferences.fields[key].default;
    if (input.type === "checkbox") input.checked = value;
    else input.value = value;
  }
  show("settingsError", false);
  text("settingsNote", "已填入默认值。点击「保存设置」后才会生效，取消可放弃修改。");
  updateSettingsButtons();
};
$("settingsSave").onclick = async () => {
  if (!preferences || saving) return;
  for (const [key,input] of controls) {
    if (!input.validity.valid) {
      const field = preferences.fields[key];
      input.focus();
      settingsError("「" + field.description + "」须为 " + field.min + " 至 " + field.max + " 的整数。");
      return;
    }
  }
  saving = true;
  updateSettingsButtons();
  show("settingsError", false);
  try {
    await bridge.apiPost("settings/save", {base:preferences.values, values:settingsValues()});
    settingsDialog.close();
    toast("设置已保存并生效");
    load(true);
  } catch (error) {
    settingsError(error);
  } finally {
    saving = false;
    updateSettingsButtons();
  }
};
$("settingsClose").onclick = $("settingsCancel").onclick = () => settingsDialog.close();
settingsDialog.oncancel = event => { if (saving) event.preventDefault(); };
document.addEventListener("dragover", event => {
  event.preventDefault();
  if (!settingsDialog.open && !$("dialog").open && !$("upload").disabled) show("drag", true);
});
document.addEventListener("dragleave", event => { if (!event.relatedTarget) show("drag", false); });
document.addEventListener("drop", event => {
  event.preventDefault();
  show("drag", false);
  if (!settingsDialog.open && (!$("dialog").open || modal?.kind === "upload")) addFiles(event.dataTransfer.files);
});
bridge?.onContext?.(setTheme);
load(true);
