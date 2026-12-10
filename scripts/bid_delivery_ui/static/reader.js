const $ = (selector) => document.querySelector(selector);

const state = {
  overview: null,
  finalDelivery: null,
  selectedBatchId: null,
  pendingBatchId: null,
  selectedImageId: null,
  imagePlan: null,
  nextOffset: null,
  loading: false,
  refreshInFlight: false,
  workflowInFlight: false,
  chapterShown: new Set(),
  reader: null,
  targetBlock: null,
  refreshTimer: null,
  workflowTimer: null,
  pollingController: null,
  lastSnapshot: "",
  productionControl: { state: "running" },
};

function icon(name, size = 15) {
  return window.BiaoshuIcons ? window.BiaoshuIcons.svg(name, size) : "";
}

function toast(message, isError = false) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.toggle("error", Boolean(isError));
  node.classList.add("show");
  clearTimeout(window.__bidToast);
  window.__bidToast = setTimeout(() => node.classList.remove("show"), 3400);
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { cache: "no-store", ...options });
  } catch (_error) {
    throw new Error("无法连接本地审校服务（服务可能已关闭或端口变化），请刷新页面或在 AI 对话中让 AI 恢复审校台后重试。");
  }
  let data = null;
  try {
    data = await response.json();
  } catch (_err) {
    throw new Error("本地服务返回了非 JSON 响应");
  }
  if (!response.ok || !data?.ok) {
    throw new Error(data?.error || "本地服务暂时不可用");
  }
  return data;
}

function statusText(value) {
  return (
    {
      preparing: "准备中",
      pending: "准备中",
      generating: "生成中",
      ai_rechecking: "AI复校中",
      ready_for_review: "复校通过，可审阅",
      revision_pending: "等待AI回修",
      revising: "AI修复中",
      regenerating: "AI修复中",
      export_pending: "待重新导出",
      confirmed: "已交付",
      awaiting_batch_review: "等待确认交付",
      awaiting_next_batch: "准备下一批",
      all_batches_confirmed: "等待最终校验",
      final_ready: "可最终确认",
      final_confirmed: "已最终确认",
    }[value] || String(value || "")
  );
}

function statusClass(value) {
  if (["ready_for_review", "confirmed", "final_ready", "final_confirmed"].includes(value)) return "success";
  if (["ai_rechecking", "revision_pending", "revising", "regenerating", "export_pending"].includes(value)) return "warning";
  return "muted";
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char])
  );
}

function canRevise(batch) {
  return batch?.status === "ready_for_review";
}

function batchScope(batch) {
  const segments = batch.segments || [];
  if (segments.length) {
    const values = segments.map((item) => `${item.number} ${item.title}`);
    return values.length > 3 ? `${values.slice(0, 2).join("、")}等 ${values.length} 个分段` : values.join("、");
  }
  const numbers = batch.chapter_numbers || [];
  return numbers.length > 1
    ? `${numbers[0]}—${numbers[numbers.length - 1]}章 · ${numbers.length}个章节`
    : `第${numbers[0] || "—"}章 · ${(batch.chapter_titles || [])[0] || ""}`;
}

function makeSnapshot(overview) {
  return JSON.stringify({
    status: overview?.delivery?.status,
    active: overview?.delivery?.active_batch_id,
    batches: (overview?.batches || []).map((item) => [item.id, item.status, item.ai_recheck?.status]),
    image: overview?.image_plan_workbook?.status,
  });
}

function userIsTypingInRevision() {
  const active = document.activeElement;
  if (!active) return false;
  return Boolean(active.closest("#revision-form, #excel-revision-form"));
}

function updateProductionControl(control) {
  if (!control || !["running", "paused"].includes(control.state)) return;
  state.productionControl = control;
  const paused = control.state === "paused";
  const banner = $("#production-control-banner");
  banner.classList.toggle("paused", paused);
  $("#production-control-title").textContent = paused ? "生产已暂停 · 进度已保存" : "生产运行中";
  $("#production-control-detail").textContent = paused
    ? "当前 AI 已暂停，进度保存在本机。需要继续时，请在 AI 对话中告诉它继续；本页面只显示状态。"
    : "AI 正在按确认授权生产。需要暂停或继续时，请在 AI 对话中告诉 AI；本页面只显示状态。";
}

function setupSidebarToggle() {
  const key = "biaoshu-master.delivery-sidebar-collapsed.v2";
  let collapsed = false;
  try {
    const saved = localStorage.getItem(key);
    if (saved === "1") collapsed = true;
  } catch (_error) {}
  const button = $("#sidebar-collapse-toggle");
  const apply = () => {
    document.body.classList.toggle("sidebar-collapsed", collapsed);
    button.innerHTML = icon(collapsed ? "panelLeftOpen" : "panelLeftClose", 15);
    button.title = collapsed ? "展开左侧状态栏" : "收起左侧状态栏";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-expanded", String(!collapsed));
  };
  apply();
  button.addEventListener("click", () => {
    collapsed = !collapsed;
    apply();
    try {
      localStorage.setItem(key, collapsed ? "1" : "0");
    } catch (_error) {}
  });
}

function setupOverviewToggle() {
  const toggleBtn = $("#toggle-overview");
  const closeBtn = $("#close-overview");
  const drawer = $("#overview-drawer");
  const setOpen = (open) => {
    drawer.hidden = !open;
    toggleBtn.setAttribute("aria-expanded", String(open));
    if (open && window.BiaoshuMotion) {
      window.BiaoshuMotion.spring(drawer, { fromY: -6, fromOpacity: 0, preset: window.BiaoshuMotion.presets.snappy });
    }
  };
  toggleBtn.addEventListener("click", () => setOpen(drawer.hidden));
  closeBtn.addEventListener("click", () => setOpen(false));
}

function openActionConfirm({ title, message, okLabel = "确认交付" }) {
  return new Promise((resolve) => {
    const modal = $("#action-confirm-modal");
    $("#action-confirm-title").textContent = title;
    $("#action-confirm-message").textContent = message;
    const okBtn = $("#action-confirm-ok");
    const cancelBtn = $("#action-confirm-cancel");
    okBtn.textContent = okLabel;
    modal.hidden = false;

    const cleanup = (accepted) => {
      modal.hidden = true;
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      resolve(accepted);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);
    const onBackdrop = (e) => {
      if (e.target === modal) cleanup(false);
    };
    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
  });
}

function renderOverview(overview) {
  state.overview = overview;
  updateProductionControl(overview.production_control);
  const project = overview.project || {};
  $("#project-name").textContent = project.name || "未命名项目";
  $("#project-title").textContent = project.name || "交付授权已确认";
  $("#project-overview").textContent = project.overview || "项目概述将在最终授权中确定。";
  $("#project-client").textContent = project.client || "";
  $("#metric-batches").textContent = overview.delivery.word_batch_count;
  $("#metric-pages").textContent = project.planned_pages ?? "—";
  $("#metric-images").textContent = project.image_count ?? "—";

  const delivery = $("#delivery-status");
  delivery.textContent = statusText(overview.delivery.status);
  delivery.className = "status-badge " + (["awaiting_batch_review", "final_ready", "final_confirmed"].includes(overview.delivery.status) ? "ready" : "wait");

  $("#excel-status").textContent = `${overview.image_plan_workbook.filename} · ${overview.image_plan_workbook.planned_image_count || 0} 张图片`;
  $("#excel-state").textContent = statusText(overview.image_plan_workbook.status);
  $("#excel-state").className = `batch-state ${statusClass(overview.image_plan_workbook.status)}`;
  $("#view-image-plan").classList.toggle("selected", Boolean(state.imagePlan && !state.selectedBatchId));

  const list = $("#batch-list");
  list.innerHTML = "";
  overview.batches.forEach((batch) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "batch-card" + (batch.readable ? " readable" : "") + (batch.id === state.selectedBatchId ? " selected" : "");
    button.disabled = !batch.readable;
    const visibleStatus = batch.display_status || batch.status;
    const recheckNote = batch.ai_recheck?.detail
      ? `<br><span class="batch-recheck-note">${escapeHtml(batch.ai_recheck.detail)}</span>`
      : "";
    button.innerHTML =
      `<div class="batch-top"><span class="batch-number">${escapeHtml(batch.order)}</span><span class="batch-state ${statusClass(visibleStatus)}">${escapeHtml(statusText(visibleStatus))}</span></div>` +
      `<h3>${escapeHtml(batchScope(batch))}</h3>` +
      `<p title="${escapeHtml(batch.export_filename)}">${escapeHtml(batch.export_filename)}<span class="batch-pages">约 ${escapeHtml(batch.planned_pages)} 页</span>${recheckNote}</p>`;
    if (batch.readable) button.addEventListener("click", () => selectBatch(batch.id));
    list.appendChild(button);
  });

  const readable = overview.batches.find((item) => item.readable);
  if (!state.selectedBatchId && !state.imagePlan && readable) {
    void selectBatch(readable.id);
  }
}

function setRevisionHeading(kicker, title, target) {
  $("#revision-kicker").textContent = kicker;
  $("#revision-title").textContent = title;
  $("#revision-target").textContent = target;
}

function clearRevision() {
  state.targetBlock = null;
  $("#revision-empty").hidden = false;
  $("#revision-form").hidden = true;
  $("#excel-revision-form").hidden = true;
  setRevisionHeading("审校修改面板", "对当前正文提出修改", "请先在中间内容区点击任意正文、列表或表格。");
}

function clearReader() {
  state.selectedBatchId = null;
  state.selectedImageId = null;
  state.imagePlan = null;
  state.nextOffset = null;
  state.chapterShown.clear();
  state.reader = null;
  $("#reader-content").innerHTML = "";
  $("#reader-content").scrollTop = 0;
  $("#reader-content").hidden = true;
  $("#reader-load-status").hidden = true;
  $("#reader-retry").hidden = true;
  $("#reader-empty").hidden = false;
  $("#reader-footer").hidden = true;
  $("#reader-title").textContent = "等待当前 AI 生成并复校 Word";
  $("#reader-meta").textContent = "每批 Word 完成导出后，会先经过 AI 复校；通过后正文才会显示在此区域。";
  $("#reader-version").hidden = true;
  $("#reader-validation").hidden = true;
  $("#confirm-batch").hidden = true;
  $("#confirm-image-plan").hidden = true;
  $("#view-image-plan").classList.remove("selected");
  clearRevision();
}

function renderFinal(final) {
  state.finalDelivery = final;
  const button = $("#confirm-final");
  const note = $("#final-action-note");
  button.hidden = false;
  button.disabled = !final.eligible || final.final_confirmed;
  if (final.final_confirmed) {
    button.innerHTML = `${icon("checkCircle", 15)}<span>全部交付已确认</span>`;
    note.textContent = final.merged_word
      ? `最终交付已锁定，并已生成合并版：${final.merged_word.filename}`
      : "最终交付已锁定，审校台服务将在完成后关闭。";
    return;
  }
  button.innerHTML = `${icon("checkCircle", 15)}<span>确认全部交付</span>`;
  if (final.eligible) {
    note.textContent = final.can_merge_word
      ? "全部批次与图片规划表已校验完毕，点击下方按钮确认最终交付（可选择合并所有批次 Word）。"
      : "全部 Word 与图片规划 Excel 均已确认、导出并完成校验，可进行最终交付。";
  } else {
    const unconfirmed = final.word_batches.filter((item) => item.status !== "confirmed");
    const excel = final.image_plan_workbook.ready ? 0 : 1;
    const pending = [];
    if (unconfirmed.length) pending.push(`${unconfirmed.length} 个 Word 批次待交付`);
    if (excel) pending.push("图片规划 Excel");
    const pageIssue = final.word_batches.find((item) => item.status === "confirmed" && !item.ready);
    if (pageIssue) pending.push(pageIssue.detail);
    note.textContent = `待完成：${pending.join("、") || "交付校验"}。`;
  }
}

async function refreshFinal(signal) {
  try {
    const data = await api("/api/final-delivery", { signal });
    if (!signal?.aborted) renderFinal(data.final_delivery);
  } catch (_error) {
    if (!signal?.aborted) $("#confirm-final").hidden = true;
  }
}

async function refreshOverview(signal) {
  const data = await api("/api/overview", { signal });
  if (signal?.aborted) return data.overview;
  renderOverview(data.overview);
  await refreshFinal(signal);
  return data.overview;
}

function canEditImagePlan(plan) {
  return plan?.status === "ready_for_review" && !plan.read_only;
}

function renderImagePlan(plan) {
  const editable = canEditImagePlan(plan);
  state.imagePlan = plan;
  state.selectedBatchId = null;
  state.targetBlock = null;
  state.reader = null;
  state.nextOffset = null;
  state.chapterShown.clear();
  if (state.overview) renderOverview(state.overview);
  $("#view-image-plan").classList.add("selected");
  $("#reader-empty").hidden = true;
  $("#reader-content").hidden = false;
  $("#reader-footer").hidden = false;
  $("#reader-validation").hidden = true;
  $("#reader-retry").hidden = true;
  $("#reader-title").textContent = "图片规划 Excel";
  $("#reader-title").title = "图片规划 Excel";
  $("#reader-meta").textContent = `${plan.filename} · 共 ${plan.image_count} 张图片 · ${statusText(plan.status)} · ${editable ? "可编辑" : "只读回看"}`;
  $("#reader-version").hidden = false;
  $("#reader-version").textContent = "图片规划";
  $("#reader-progress").textContent = `已加载 ${plan.image_count} / ${plan.image_count} 条图片规划记录`;
  $("#reader-load-status").hidden = true;
  $("#confirm-batch").hidden = true;
  $("#confirm-image-plan").hidden = !editable;

  const rows = plan.images
    .map(
      (image) =>
        `<tr class="image-plan-row" data-image-id="${escapeHtml(image.id)}">` +
        `<td>${escapeHtml(image.figure_no)}</td>` +
        `<td><strong>${escapeHtml(image.name)}</strong><small>${escapeHtml(image.type)}</small></td>` +
        `<td>${escapeHtml(`${image.chapter_number} ${image.chapter_title}`)}<small>${escapeHtml(`${image.position.outline_number} ${image.position.outline_title}`)}</small></td>` +
        `<td>${escapeHtml(image.purpose)}</td></tr>`
    )
    .join("");

  $("#reader-content").innerHTML =
    `<section class="image-plan-preview"><div class="image-plan-intro"><strong>图片规划清单</strong><span>${editable ? "点击任一记录，在右侧直接编辑" : "点击任一记录，在右侧查看详情"}</span></div>` +
    `<div class="image-plan-table-wrap"><table class="image-plan-table"><colgroup><col><col><col><col></colgroup>` +
    `<thead><tr><th scope="col">图号</th><th scope="col">图片名称 / 类型</th><th scope="col">放置位置</th><th scope="col">用途 / 核心表达</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  $("#reader-content").scrollTop = 0;

  document.querySelectorAll(".image-plan-row").forEach((row) =>
    row.addEventListener("click", () => selectImagePlanRecord(row.dataset.imageId))
  );
  const selected = plan.images.find((image) => image.id === state.selectedImageId) || plan.images[0];
  if (selected) {
    selectImagePlanRecord(selected.id);
  } else {
    state.selectedImageId = null;
    $("#revision-empty").hidden = true;
    $("#revision-form").hidden = true;
    $("#excel-revision-form").hidden = true;
    setRevisionHeading("图片规划", "查看图片规划", "当前没有图片规划记录。");
  }
}

async function viewImagePlan() {
  try {
    const plan = (await api("/api/image-plan")).image_plan;
    renderImagePlan(plan);
  } catch (error) {
    toast(error.message, true);
  }
}

function selectImagePlanRecord(imageId) {
  const plan = state.imagePlan;
  const image = plan?.images.find((item) => item.id === imageId);
  if (!image) return;
  state.selectedImageId = imageId;
  document.querySelectorAll(".image-plan-row").forEach((row) =>
    row.classList.toggle("selected", row.dataset.imageId === imageId)
  );
  $("#revision-form").hidden = true;
  $("#revision-empty").hidden = true;
  $("#excel-revision-form").hidden = false;
  const editable = canEditImagePlan(plan);
  const target = `${image.figure_no} · ${image.position.outline_number} ${image.position.outline_title}`;
  setRevisionHeading(
    editable ? "审校修改面板" : "图片规划",
    editable ? "编辑当前图片规划" : "查看图片规划",
    editable ? target : `${target} · ${plan.status === "confirmed" ? "已确认交付并锁定" : "只读回看"}`,
  );
  $("#excel-position-context").textContent = `固定位置：${image.chapter_number} ${image.chapter_title} · ${image.position.outline_number} ${image.position.outline_title}`;
  $("#excel-name").value = image.name || "";
  $("#excel-type").value = image.type || "";
  $("#excel-purpose").value = image.purpose || "";
  $("#excel-core-nodes").value = (image.core_nodes || []).join("\n");
  $("#excel-composition").value = image.composition || "";
  $("#excel-orientation").value = image.orientation || "landscape";
  $("#excel-placement-note").value = image.position?.placement_note || "";
  $("#excel-overview").checked = Boolean(image.is_chapter_overview);
  $("#excel-revision-mode").value = "direct";
  updateImagePlanRevisionMode();
}

async function selectBatch(batchId, { force = false } = {}) {
  if (state.loading) {
    state.pendingBatchId = batchId;
    return;
  }
  if (!force && batchId === state.selectedBatchId) return;
  state.selectedBatchId = batchId;
  state.pendingBatchId = null;
  state.selectedImageId = null;
  state.imagePlan = null;
  state.nextOffset = null;
  state.chapterShown.clear();
  state.reader = null;
  $("#reader-content").innerHTML = "";
  $("#reader-content").scrollTop = 0;
  $("#reader-content").hidden = false;
  $("#reader-empty").hidden = true;
  $("#reader-footer").hidden = false;
  $("#reader-retry").hidden = true;
  $("#confirm-image-plan").hidden = true;
  $("#view-image-plan").classList.remove("selected");
  updateReaderLoadStatus();
  if (!userIsTypingInRevision()) clearRevision();
  if (state.overview) renderOverview(state.overview);
  await loadPage(true);
}

function chapterTitle(chapterId, reader) {
  const item = reader.chapters.find((chapter) => chapter.id === chapterId);
  return item ? `${item.number} ${item.title}` : "";
}

function editableText(block) {
  if (block.type === "paragraph") return block.text;
  if (block.type === "list") return block.items.join("\n");
  return [block.columns, ...block.rows].map((row) => row.join("\t")).join("\n");
}

function blockLabel(block) {
  return { paragraph: "正文段落", list: "列表", table: "表格" }[block.type] || "内容";
}

function selectEditableBlock(block, node, reader) {
  if (!canRevise(reader.batch)) return;
  document.querySelectorAll(".body-text.selected,.source-list.selected,.source-table.selected").forEach((item) => item.classList.remove("selected"));
  node.classList.add("selected");
  state.targetBlock = { block, reader };
  $("#revision-empty").hidden = true;
  $("#excel-revision-form").hidden = true;
  $("#revision-form").hidden = false;
  setRevisionHeading("审校修改面板", "对当前正文提出修改", `当前${blockLabel(block)}：${chapterTitle(block.chapter_id, reader)} · 内容 #${block.order}`);
  $("#revision-mode").value = "direct";
  updateRevisionMode();
}

function renderBlock(block, reader) {
  const article = $("#reader-content");
  const holder = document.createElement("section");
  holder.className = "source-block";
  if (!state.chapterShown.has(block.chapter_id)) {
    state.chapterShown.add(block.chapter_id);
    const heading = document.createElement("h3");
    heading.className = "chapter-heading";
    heading.textContent = chapterTitle(block.chapter_id, reader);
    holder.classList.add("chapter-start");
    holder.appendChild(heading);
  }
  if (block.type === "heading") {
    const node = document.createElement(`h${Math.min(6, Math.max(2, Number(block.level) || 2))}`);
    node.className = "inline-heading";
    node.textContent = `${block.number} ${block.title}`;
    holder.appendChild(node);
  } else if (block.type === "paragraph") {
    const node = document.createElement("p");
    node.className = "body-text" + (canRevise(reader.batch) ? " editable" : "");
    node.textContent = block.text;
    if (canRevise(reader.batch)) node.addEventListener("click", () => selectEditableBlock(block, node, reader));
    holder.appendChild(node);
  } else if (block.type === "list") {
    const node = document.createElement("ul");
    node.className = "source-list" + (canRevise(reader.batch) ? " editable" : "");
    block.items.forEach((item) => {
      const li = document.createElement("li");
      li.textContent = item;
      node.appendChild(li);
    });
    if (canRevise(reader.batch)) node.addEventListener("click", () => selectEditableBlock(block, node, reader));
    holder.appendChild(node);
  } else if (block.type === "table") {
    const table = document.createElement("table");
    table.className = "source-table" + (canRevise(reader.batch) ? " editable" : "");
    const header = document.createElement("tr");
    block.columns.forEach((value) => {
      const cell = document.createElement("th");
      cell.textContent = value;
      header.appendChild(cell);
    });
    table.appendChild(header);
    block.rows.forEach((row) => {
      const tr = document.createElement("tr");
      row.forEach((value) => {
        const td = document.createElement("td");
        td.textContent = value;
        tr.appendChild(td);
      });
      table.appendChild(tr);
    });
    if (canRevise(reader.batch)) table.addEventListener("click", () => selectEditableBlock(block, table, reader));
    const wrapper = document.createElement("div");
    wrapper.className = "source-table-wrap";
    wrapper.tabIndex = 0;
    wrapper.setAttribute("role", "region");
    wrapper.setAttribute("aria-label", "Word 表格，可横向滚动");
    wrapper.appendChild(table);
    holder.appendChild(wrapper);
  } else if (block.type === "image_placeholder" || block.type === "material_placeholder") {
    const box = document.createElement("div");
    box.className = "placeholder " + (block.type === "material_placeholder" ? "material" : "");
    const title = document.createElement("strong");
    title.textContent = block.type === "image_placeholder" ? `【图片占位】${block.figure_no} · ${block.name}` : `【待补材料】${block.label}`;
    const note = document.createElement("p");
    note.textContent = block.note;
    box.append(title, note);
    holder.appendChild(box);
  } else {
    holder.className = "page-break";
  }
  article.appendChild(holder);
}

function updateReaderLoadStatus() {
  const node = $("#reader-load-status");
  if (!state.selectedBatchId) {
    node.hidden = true;
    return;
  }
  node.hidden = false;
  if (state.loading) node.textContent = "正在加载后续内容…";
  else if (!state.reader) node.textContent = "正在载入正文…";
  else if (state.nextOffset === null) node.textContent = "全文已加载";
  else node.textContent = "向下滚动自动加载后续内容";
}

function maybeLoadReaderPage() {
  const viewport = $("#reader-content");
  if (!state.selectedBatchId || state.loading || state.nextOffset === null || viewport.hidden) return;
  const remaining = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight;
  if (remaining <= Math.max(220, viewport.clientHeight * 0.3)) void loadPage(false);
}

async function loadPage(reset = false) {
  if (state.loading || !state.selectedBatchId) return;
  const batchId = state.selectedBatchId;
  const offset = reset ? 0 : state.nextOffset;
  if (!reset && !Number.isInteger(offset)) return;
  state.loading = true;
  $("#reader-retry").hidden = true;
  updateReaderLoadStatus();
  let loaded = false;
  try {
    const viewport = $("#reader-content");
    if (reset) {
      viewport.innerHTML = "";
      viewport.scrollTop = 0;
      state.chapterShown.clear();
      state.reader = null;
    }
    const payload = await api(`/api/batches/${encodeURIComponent(batchId)}/reader?offset=${offset}&limit=30`);
    if (state.selectedBatchId !== batchId) return;
    const reader = payload.reader;
    state.reader = reader;
    reader.blocks.forEach((block) => renderBlock(block, reader));
    state.nextOffset = reader.paging.next_offset;

    const readerTitle = `第 ${reader.batch.order} 批 · ${batchScope(reader.batch)}`;
    $("#reader-title").textContent = readerTitle;
    $("#reader-title").title = readerTitle;
    $("#reader-meta").textContent = `${reader.batch.export_filename} · 计划 ${reader.batch.planned_pages} 页${reader.batch.actual_pages ? ` · 实际 ${reader.batch.actual_pages} 页` : ""} · ${statusText(reader.batch.status)}`;
    $("#reader-version").hidden = false;
    $("#reader-version").textContent = `源稿 v${reader.batch.source_version}`;
    $("#reader-progress").textContent = `已加载 ${Math.min(reader.paging.offset + reader.blocks.length, reader.paging.total)} / ${reader.paging.total} 个内容块`;
    $("#confirm-batch").hidden = reader.batch.status !== "ready_for_review";
    loaded = true;

    if (reset) {
      try {
        const validation = await api(`/api/batches/${encodeURIComponent(batchId)}/validation`);
        const page = validation.word_validation.validation.page_verification || {};
        const ai = reader.batch.ai_recheck?.summary || {};
        const estimated = Number.isInteger(page.estimated_pages) ? ` · 预计 ${page.estimated_pages} 页` : "";
        $("#reader-validation").innerHTML = `${icon("shieldCheck", 14)}<span>AI 复校通过 · ${escapeHtml(ai.checked_blocks ?? "—")} 个内容块已核验 · 本地结构与导出校验通过${escapeHtml(estimated)}</span>`;
        $("#reader-validation").hidden = false;
      } catch (_error) {
        $("#reader-validation").hidden = true;
      }
    }
  } catch (error) {
    toast(error.message, true);
    $("#reader-load-status").textContent = state.reader ? "后续内容加载失败" : "正文加载失败";
    $("#reader-load-status").hidden = false;
    $("#reader-retry").hidden = false;
  } finally {
    state.loading = false;
    if (loaded) {
      updateReaderLoadStatus();
      requestAnimationFrame(maybeLoadReaderPage);
    }
    if (state.pendingBatchId && state.pendingBatchId !== state.selectedBatchId) {
      const next = state.pendingBatchId;
      state.pendingBatchId = null;
      void selectBatch(next);
    }
  }
}

function updateRevisionMode() {
  const mode = $("#revision-mode").value;
  const isDirect = mode === "direct";
  const type = state.targetBlock?.block.type;
  const directLabel =
    type === "list"
      ? "修改后的列表（每行一项）"
      : type === "table"
      ? "修改后的表格（首行表头，Tab 分列）"
      : "修改后的正文";
  $("#revision-label").textContent = isDirect ? directLabel : "希望 AI 如何整段改写";
  $("#revision-text").placeholder = isDirect
    ? type === "table"
      ? "首行填写表头，后续每行为一行数据；使用 Tab 分隔每列。"
      : type === "list"
      ? "每行填写一个列表项。"
      : "输入修改后的完整正文，保存后本批 Word 将立即本地重导出。"
    : "例如：补足操作目标、作业步骤、质量验证和闭环要求，保持正式投标口径。";
  $("#revision-help").textContent = isDirect
    ? "人工直接修改支持正文、列表和表格；将立即保存并由本地渲染器重导出，不会唤醒 AI。"
    : "AI 整段改写会把目标内容和改写要求交给当前对话；AI 完成后会回到本页供你确认。";
  $("#submit-revision").textContent = isDirect ? "保存直接修改并重导出" : "提交 AI 整段改写";
  if (state.targetBlock) $("#revision-text").value = isDirect ? editableText(state.targetBlock.block) : "";
}

function directPayload(target, text) {
  const base = { block_id: target.block.id, source_sha256: target.reader.batch.source_sha256 };
  if (target.block.type === "paragraph") return { ...base, replacement_text: text };
  if (target.block.type === "list")
    return {
      ...base,
      replacement_items: text
        .split("\n")
        .map((item) => item.trim())
        .filter(Boolean),
    };
  const lines = text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => line.split("\t").map((cell) => cell.trim()));
  if (!lines.length || !lines[0].length) throw new Error("表格至少需要一行表头。");
  return { ...base, replacement_columns: lines[0], replacement_rows: lines.slice(1) };
}

async function submitRevision() {
  const target = state.targetBlock;
  if (!target) {
    toast("请先选择正文、列表或表格。", true);
    return;
  }
  const text = $("#revision-text").value.trim();
  if (!text) {
    toast("请填写修改内容。", true);
    return;
  }
  const mode = $("#revision-mode").value;
  const button = $("#submit-revision");
  button.disabled = true;
  try {
    if (mode === "direct") {
      await api(`/api/batches/${encodeURIComponent(target.reader.batch.id)}/direct-edits`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(directPayload(target, text)),
      });
      toast("人工修改已保存并重导出；当前批次进入 AI 复校，通过后将重新开放审校。");
    } else {
      const data = await api(`/api/batches/${encodeURIComponent(target.reader.batch.id)}/ai-requests`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          block_id: target.block.id,
          source_sha256: target.reader.batch.source_sha256,
          instruction: text,
        }),
      });
      toast(`已保存 ${data.ai_request.request.id}；等待 AI 完成整段改写并复校。`);
    }
    clearReader();
    await refreshOverview();
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function updateImagePlanRevisionMode() {
  const editable = canEditImagePlan(state.imagePlan);
  const mode = $("#excel-revision-mode");
  const save = $("#save-image-plan");
  const isDirect = !editable || mode.value === "direct";
  mode.hidden = !editable;
  $('label[for="excel-revision-mode"]').hidden = !editable;
  save.hidden = !editable;
  $("#excel-revision-form").querySelectorAll("input, select, textarea").forEach((field) => {
    field.disabled = !editable;
  });
  $("#excel-direct-fields").hidden = !isDirect;
  $("#excel-ai-fields").hidden = isDirect;
  if (!editable) {
    $("#excel-revision-help").textContent = "当前为只读回看模式；如需修改请从前序图片规划阶段重新开启。";
    return;
  }
  $("#excel-revision-help").textContent = isDirect
    ? "人工修改会立即保存并本地重导出，不会唤醒 AI。"
    : "AI 改写只会保存修改请求并唤醒当前对话；AI 完成后会重新导出 Excel 供你确认。";
  save.textContent = isDirect ? "保存图片规划修改并重导出" : "提交 AI 图片规划改写";
}

async function saveImagePlan() {
  const plan = state.imagePlan;
  const image = plan?.images.find((item) => item.id === state.selectedImageId);
  if (!plan || !image) {
    toast("请先选择一条图片规划记录。", true);
    return;
  }
  if (!canEditImagePlan(plan)) return;
  const mode = $("#excel-revision-mode").value;
  const button = $("#save-image-plan");
  if (mode === "ai") {
    const instruction = $("#excel-ai-instruction").value.trim();
    if (!instruction) {
      toast("请填写希望 AI 如何改写。", true);
      return;
    }
    button.disabled = true;
    try {
      const data = await api("/api/image-plan/ai-requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image_id: image.id, source_sha256: plan.source_sha256, instruction }),
      });
      toast(`已保存 ${data.ai_request.request.id}；等待 AI 改写图片规划。`);
      clearRevision();
      await refreshOverview();
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = false;
    }
    return;
  }

  const replacement = {
    name: $("#excel-name").value.trim(),
    type: $("#excel-type").value.trim(),
    purpose: $("#excel-purpose").value.trim(),
    core_nodes: $("#excel-core-nodes")
      .value.split("\n")
      .map((item) => item.trim())
      .filter(Boolean),
    composition: $("#excel-composition").value.trim(),
    orientation: $("#excel-orientation").value,
    placement_note: $("#excel-placement-note").value.trim(),
    is_chapter_overview: $("#excel-overview").checked,
  };
  if (
    Object.entries(replacement).some(
      ([key, value]) => key !== "is_chapter_overview" && (Array.isArray(value) ? !value.length : !value)
    )
  ) {
    toast("请完整填写图片规划的必填内容。", true);
    return;
  }
  button.disabled = true;
  try {
    await api("/api/image-plan/direct-edits", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ image_id: image.id, source_sha256: plan.source_sha256, replacement }),
    });
    toast("人工修改已保存并完成本地重导出；可直接确认 Excel。");
    await refreshOverview();
    await viewImagePlan();
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function confirmBatch() {
  const reader = state.reader;
  if (!reader || reader.batch.status !== "ready_for_review") return;
  const ok = await openActionConfirm({
    title: `确认并交付第 ${reader.batch.order} 批 Word`,
    message: `确认后将把「${reader.batch.export_filename}」发布至授权交付目录并锁定本批，随后解锁下一批生产。是否继续？`,
    okLabel: "确认并交付本批 Word",
  });
  if (!ok) return;
  const button = $("#confirm-batch");
  button.disabled = true;
  try {
    const result = await api(`/api/batches/${encodeURIComponent(reader.batch.id)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const path = result.event?.payload?.delivery_output_path;
    toast(path ? `本批已交付至：${path}` : "本批已交付；下一批已解锁。");
    clearReader();
    await refreshOverview();
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function confirmImagePlan() {
  const plan = state.imagePlan;
  if (!plan || plan.status !== "ready_for_review") return;
  const ok = await openActionConfirm({
    title: "确认并交付图片规划 Excel",
    message: `确认后将把「${plan.filename}」发布至授权交付目录并锁定。是否继续？`,
    okLabel: "确认并交付 Excel",
  });
  if (!ok) return;
  const button = $("#confirm-image-plan");
  button.disabled = true;
  try {
    const result = await api("/api/image-plan/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const path = result.event?.payload?.delivery_output_path;
    toast(path ? `图片规划 Excel 已交付至：${path}` : "图片规划 Excel 已确认交付。");
    await refreshOverview();
    await viewImagePlan();
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function startPolling() {
  state.pollingController = new AbortController();
  const { signal } = state.pollingController;
  state.refreshTimer = window.setInterval(() => autoRefresh(signal), 1500);
  state.workflowTimer = window.setInterval(() => watchWorkflow(signal), 1200);
}

function stopPolling() {
  clearInterval(state.refreshTimer);
  clearInterval(state.workflowTimer);
  state.pollingController?.abort();
  state.pollingController = null;
  state.refreshTimer = null;
  state.workflowTimer = null;
}

async function shutdownDeliveryService() {
  try {
    await api("/api/shutdown", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
  } catch (_error) {}
}

function openFinalConfirmModal() {
  const final = state.finalDelivery;
  if (!final || !final.eligible || final.final_confirmed) return;

  const list = $("#final-deliverable-list");
  const rows = [];
  (final.word_batches || []).forEach((item, idx) => {
    rows.push(
      `<div class="deliverable-row"><span class="tag">第 ${idx + 1} 批 Word</span><span>${escapeHtml(item.filename)}</span></div>`
    );
  });
  if (final.image_plan_workbook?.filename) {
    rows.push(
      `<div class="deliverable-row"><span class="tag excel">图片规划</span><span>${escapeHtml(final.image_plan_workbook.filename)}</span></div>`
    );
  }
  if (final.delivery_output_dir) {
    rows.push(
      `<div class="deliverable-row"><span class="tag">保存目录</span><span>${escapeHtml(final.delivery_output_dir)}</span></div>`
    );
  }
  list.innerHTML = rows.join("");

  const canMerge = Boolean(final.can_merge_word);
  $("#final-merge-box").hidden = !canMerge;
  $("#final-only-btn").hidden = !canMerge;
  if (canMerge) {
    $("#final-batch-count").textContent = String(final.word_batch_count || final.word_batches.length);
    $("#final-merge-filename").textContent = final.default_merged_filename || "完整合并版.docx";
    $("#final-merge-btn").innerHTML = `${icon("merge", 15)}<span>确认交付并合并生成完整 Word</span>`;
  } else {
    $("#final-merge-btn").innerHTML = `${icon("checkCircle", 15)}<span>确认全部交付</span>`;
  }

  $("#final-confirm-modal").hidden = false;
}

function deliveryOutputPath(directory, filename) {
  if (!directory) return filename;
  const separator = directory.includes("\\") ? "\\" : "/";
  return directory.replace(/[\\/]+$/, "") + separator + filename;
}

async function executeFinalConfirm(wantMerge) {
  const mergeBtn = $("#final-merge-btn");
  const onlyBtn = $("#final-only-btn");
  const cancelBtn = $("#final-cancel-btn");
  const mainBtn = $("#confirm-final");
  mergeBtn.disabled = true;
  onlyBtn.disabled = true;
  cancelBtn.disabled = true;
  mainBtn.disabled = true;

  const submitBtn = wantMerge || onlyBtn.hidden ? mergeBtn : onlyBtn;
  const prevLabel = submitBtn.innerHTML;
  if (wantMerge) {
    submitBtn.innerHTML = `${icon("sparkles", 15)}<span>正在合并全部批次 Word 并锁定交付…</span>`;
  } else {
    submitBtn.textContent = "正在锁定交付…";
  }

  stopPolling();
  try {
    const res = await api("/api/final-delivery/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ merge_word: Boolean(wantMerge) }),
    });
    $("#final-confirm-modal").hidden = true;

    const doneRows = [];
    const merged = res.merged_word;
    if (merged?.delivery_output_path) {
      doneRows.push(
        `<div class="deliverable-row"><span class="tag merged">完整合并 Word</span><span>${escapeHtml(merged.delivery_output_path)}</span></div>`
      );
    }
    const final = res.final_delivery || state.finalDelivery;
    const outputDir = final?.delivery_output_dir || "";
    (final?.word_batches || []).forEach((item, idx) => {
      const fullPath = deliveryOutputPath(outputDir, item.filename);
      doneRows.push(
        `<div class="deliverable-row"><span class="tag">第 ${idx + 1} 批 Word</span><span>${escapeHtml(fullPath)}</span></div>`
      );
    });
    const excelFilename = final?.image_plan_workbook?.filename;
    const excelPath = res.event?.payload?.delivery_output_path || (excelFilename && deliveryOutputPath(outputDir, excelFilename));
    if (excelPath) {
      doneRows.push(
        `<div class="deliverable-row"><span class="tag excel">图片规划 Excel</span><span>${escapeHtml(excelPath)}</span></div>`
      );
    }

    $("#final-done-list").innerHTML = doneRows.join("");
    $("#final-done-title").textContent = merged ? "全部交付完成，已生成完整合并版 Word" : "全部交付已完成";
    $("#final-done-modal").hidden = false;
    toast(merged ? `已生成完整合并版 Word：${merged.filename}` : "最终交付已确认并锁定。");

    await shutdownDeliveryService();
  } catch (error) {
    toast(error.message, true);
    submitBtn.innerHTML = prevLabel;
    mergeBtn.disabled = false;
    onlyBtn.disabled = false;
    cancelBtn.disabled = false;
    mainBtn.disabled = false;
    startPolling();
  }
}

async function autoRefresh(signal) {
  if (signal.aborted || document.hidden || state.refreshInFlight) return;
  state.refreshInFlight = true;
  try {
    const overview = await refreshOverview(signal);
    if (signal.aborted) return;
    const snapshot = makeSnapshot(overview);
    if (snapshot !== state.lastSnapshot) {
      state.lastSnapshot = snapshot;
      if (state.selectedBatchId) {
        const selected = overview.batches.find((item) => item.id === state.selectedBatchId);
        if (!selected?.readable) {
          clearReader();
        } else if (state.reader?.batch?.status !== selected.status && !userIsTypingInRevision()) {
          await selectBatch(state.selectedBatchId, { force: true });
        }
      } else if (state.imagePlan && state.imagePlan.status !== overview.image_plan_workbook?.status) {
        await viewImagePlan();
      }
    }
  } catch (_error) {
  } finally {
    state.refreshInFlight = false;
  }
}

async function watchWorkflow(signal) {
  if (signal.aborted || document.hidden || state.workflowInFlight) return;
  state.workflowInFlight = true;
  try {
    const response = await fetch("/api/workflow-link", { cache: "no-store", signal });
    const data = await response.json();
    if (signal.aborted || !response.ok || !data.ok) return;
    if (!data.delivery_active) {
      stopPolling();
      location.replace(data.confirmation_url || "http://127.0.0.1:5380/final.html?view=stage4");
    }
  } catch (_error) {
  } finally {
    state.workflowInFlight = false;
  }
}

async function openConfirmedStage(stage) {
  try {
    const response = await fetch("/api/workflow-link", { cache: "no-store" });
    const data = await response.json();
    const base = data.confirmation_url || "http://127.0.0.1:5380/final.html?view=stage4";
    const url = new URL(base);
    url.pathname = stage === "stage1" ? "/" : stage === "stage2" ? "/framework.html" : "/images.html";
    url.search = `?view=${stage}`;
    location.href = url.toString();
  } catch (_error) {
    toast("确认台地址暂时不可用，请稍后重试。", true);
  }
}

/* ── Event Bindings ── */
$("#reader-content").addEventListener("scroll", maybeLoadReaderPage, { passive: true });
$("#reader-retry").addEventListener("click", () => void loadPage(!state.reader));
$("#confirm-batch").addEventListener("click", confirmBatch);
$("#confirm-image-plan").addEventListener("click", confirmImagePlan);
$("#confirm-final").addEventListener("click", openFinalConfirmModal);
$("#final-cancel-btn").addEventListener("click", () => {
  $("#final-confirm-modal").hidden = true;
});
$("#final-only-btn").addEventListener("click", () => void executeFinalConfirm(false));
$("#final-merge-btn").addEventListener("click", () => void executeFinalConfirm(Boolean(state.finalDelivery?.can_merge_word)));
$("#final-done-close").addEventListener("click", () => {
  window.close();
  toast("你可以安全关闭当前浏览器标签页，回到 AI 对话查看汇总。");
});
$("#revision-mode").addEventListener("change", updateRevisionMode);
$("#submit-revision").addEventListener("click", submitRevision);
$("#view-image-plan").addEventListener("click", viewImagePlan);
$("#save-image-plan").addEventListener("click", saveImagePlan);
$("#excel-revision-mode").addEventListener("change", updateImagePlanRevisionMode);

setupSidebarToggle();
setupOverviewToggle();
document.querySelectorAll(".stage-link[data-stage]").forEach((node) =>
  node.addEventListener("click", () => openConfirmedStage(node.dataset.stage))
);

(async () => {
  try {
    await refreshOverview();
    state.lastSnapshot = makeSnapshot(state.overview);
    startPolling();
  } catch (error) {
    toast(error.message, true);
    $("#project-name").textContent = "交付清单不可用";
  }
})();
