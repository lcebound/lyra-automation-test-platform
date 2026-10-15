/* Shared workspace for requirements, reviewed cases and automation tasks. */
let generationTaskPollTimer = null;
let generationTaskSelection = "";
let generationHistoryRequest = 0;

function setGenerationStage(stage, updateLocation = true) {
  const selected = stage === "automation" ? "automation" : "design";
  document.querySelector("#generationDesignStage").hidden = selected !== "design";
  document.querySelector("#generationAutomationStage").hidden = selected !== "automation";
  document.querySelectorAll("[data-generation-stage]").forEach((button) => {
    const active = button.dataset.generationStage === selected;
    button.setAttribute("aria-selected", String(active));
    button.classList.toggle("primary-button", active);
    button.classList.toggle("secondary-button", !active);
  });
  if (updateLocation) {
    const params = new URLSearchParams({ stage: selected });
    if (activeTestDesignJobId) params.set("job", activeTestDesignJobId);
    if (generationTaskSelection) params.set("task", generationTaskSelection);
    window.history.replaceState(null, "", `#test-generation?${params}`);
  }
}

async function selectGenerationJob(jobId) {
  if (testDesignPollTimer) clearTimeout(testDesignPollTimer);
  activeTestDesignJobId = jobId;
  latestTestDesignCases = [];
  els.testDesignResults.innerHTML = "";
  els.testDesignConfirmations.innerHTML = "";
  if (!jobId) {
    els.testDesignProgress.innerHTML = '<div class="empty-state"><strong>新建需求</strong><span>快捷需求和完整需求使用同一套用例校验与评审。</span></div>';
    els.testDesignJobStatus.textContent = "尚未创建";
    els.testDesignGenerateBtn.disabled = false;
    return;
  }
  await pollTestDesignJob(jobId);
}

async function loadGenerationHistory(restore = false) {
  const request = ++generationHistoryRequest;
  try {
    const [jobs, tasks] = await Promise.all([
      getJson("/api/test-design/jobs?limit=50"), getJson("/api/agent/tasks?limit=50"),
    ]);
    if (request !== generationHistoryRequest) return;
    els.generationJobSelect.innerHTML = '<option value="">新建需求</option>' + jobs.map((job) =>
      `<option value="${escapeHtml(job.id)}">${escapeHtml(job.title)} · ${escapeHtml(statusText(job.status))}</option>`).join("");
    els.generationTaskSelect.innerHTML = '<option value="">选择自动化任务</option>' + tasks.map((task) => {
      const spec = task.result?.testspec || {};
      return `<option value="${escapeHtml(task.id)}">${escapeHtml(spec.test_name || task.message)} · ${escapeHtml(statusText(task.status))}${spec.source_case_id ? ` · v${Number(spec.design_version || 1)}` : " · 历史快捷任务"}</option>`;
    }).join("");
    els.generationJobSelect.value = activeTestDesignJobId;
    els.generationTaskSelect.value = generationTaskSelection;
    if (restore) {
      const location = parseViewHash();
      const jobId = location.params.get("job") || jobs[0]?.id || "";
      const taskId = location.params.get("task") || tasks[0]?.id || "";
      if (jobId) { els.generationJobSelect.value = jobId; await selectGenerationJob(jobId); }
      if (taskId) await selectGenerationTask(taskId, false);
    }
  } catch (error) {
    els.testDesignJobStatus.textContent = `历史加载失败：${error.message}`;
  }
}

function generationTaskIsRunning(status) {
  return ["OPERATION_QUEUED", "TESTSPEC_GENERATING", "EVIDENCE_PLANNING", "EXPLORING", "CODE_GENERATING", "BUILDING", "RUNNING_TEST", "PATCH_APPROVED"].includes(status);
}

async function selectGenerationTask(taskId, reveal = true) {
  generationTaskSelection = taskId;
  if (generationTaskPollTimer) clearTimeout(generationTaskPollTimer);
  stopAgentProgressPolling();
  if (!taskId) {
    lastAgentTask = null;
    document.querySelector("#generationTaskSummary").innerHTML = "";
    els.agentTaskDetail.innerHTML = '<div class="empty-state"><strong>选择自动化任务</strong><span>从上方历史列表选择任务，或批准设计用例后创建实现。</span></div>';
    return;
  }
  const response = await getJson(`/api/agent/tasks/${encodeURIComponent(taskId)}`);
  if (generationTaskSelection !== taskId) return;
  renderAgentTask(response);
  els.generationTaskSelect.value = taskId;
  if (reveal) { switchView("test-generation"); setGenerationStage("automation"); }
  watchGenerationTask(response);
}

function watchGenerationTask(response) {
  const task = response.task;
  generationTaskSelection = task.id;
  if (generationTaskPollTimer) clearTimeout(generationTaskPollTimer);
  if (!generationTaskIsRunning(task.status)) { void loadAgentDrafts(); return; }
  generationTaskPollTimer = setTimeout(async () => {
    if (generationTaskSelection !== task.id) return;
    try {
      const next = await getJson(`/api/agent/tasks/${encodeURIComponent(task.id)}`);
      if (generationTaskSelection !== task.id) return;
      renderAgentTask(next);
      renderAgentProgress(next);
      watchGenerationTask(next);
    } catch (error) {
      document.querySelector("#generationTaskSummary").textContent = `任务查询失败：${error.message}；可从任务列表重新选择继续。`;
    }
  }, 1000);
}

function renderGenerationTaskSummary(task) {
  const spec = task.result?.testspec || {};
  const execution = task.result?.execution || {};
  const current = latestTestDesignCases.find((record) => record.case.case_id === spec.source_case_id)?.case;
  const stale = current && current.version !== spec.design_version;
  const consumed = Number(task.result?.artifacts?.llm_tokens_consumed || 0);
  const budget = Number(task.result?.generation_policy?.token_budget || 200000);
  const checks = [
    ["静态校验", task.result?.patch_guard?.status === "pass" ? "通过" : "未通过 / 未执行"],
    ["编译", execution.build?.executed === true && execution.build?.passed === true ? "通过" : "未通过 / 未执行"],
    ["测试发现", execution.discovery?.executed === true && execution.discovery?.status === "found" ? "已发现" : "未发现 / 未执行"],
    ["实际执行", execution.test?.executed === true && execution.test?.passed === true && execution.test?.status === "passed" ? "通过" : "未通过 / 未执行"],
  ];
  document.querySelector("#generationTaskSummary").innerHTML = `
    <div class="generation-task-context"><strong>${escapeHtml(spec.source_case_id ? `来源用例：${spec.source_case_id} · v${spec.design_version}` : "历史快捷生成任务")}</strong>
    ${stale ? '<p class="agent-validation-errors">源用例已有新版本；当前任务保留旧版结果。请重新批准源用例并生成新版实现。</p>' : ""}
    ${spec.source_case_id ? `<button class="secondary-button compact-button" type="button" data-generation-source="${escapeHtml(spec.source_case_id)}">返回源用例</button>` : ""}
    <p class="step">实现模型预算：${consumed.toLocaleString()} / ${budget.toLocaleString()} token · 模型配置与第一阶段共用</p>
    <div class="generation-evidence">${checks.map(([label, value]) => `<span><b>${label}</b>${value}</span>`).join("")}</div></div>`;
  generationTaskSelection = task.id;
  const select = els.generationTaskSelect;
  if (!Array.from(select.options).some((item) => item.value === task.id)) {
    const option = document.createElement("option"); option.value = task.id;
    option.textContent = `${spec.test_name || task.message} · ${statusText(task.status)}`;
    select.append(option);
  }
  select.value = task.id;
}

function applyGenerationInputMode() {
  const quick = els.testDesignForm.querySelector('[name="generation_input_mode"]:checked')?.value !== "full";
  els.testDesignContentInput.rows = quick ? 5 : 12;
  els.testDesignContentInput.closest("label").querySelector("span").textContent = quick ? "测试需求" : "完整需求";
}

function openGenerationCaseEditor(caseId) {
  const record = latestTestDesignCases.find((item) => item.case.case_id === caseId);
  if (!record) throw new Error("请先加载源用例所在的生成任务。");
  let dialog = document.querySelector("#generationCaseEditor");
  if (!dialog) { dialog = document.createElement("dialog"); dialog.id = "generationCaseEditor"; dialog.className = "generation-case-editor"; document.body.append(dialog); }
  const value = record.case;
  dialog.innerHTML = `<form class="form-grid"><h3 class="field-wide">修改用例 · v${Number(value.version)}</h3><p class="step field-wide">保存后需要重新批准，并生成新版实现。需求来源与步骤标识会保留。</p>
    <label class="field-wide"><span>标题</span><input name="title" value="${escapeHtml(value.title)}" required /></label>
    <label class="field-wide"><span>测试目标</span><textarea name="objective" required>${escapeHtml(value.objective)}</textarea></label>
    ${(value.preconditions || []).map((item, i) => `<label class="field-wide"><span>前置条件 ${i + 1}</span><input name="precondition-${i}" value="${escapeHtml(item.text)}" required /></label>`).join("")}
    ${value.steps.map((step, i) => `<label><span>动作 ${i + 1}</span><textarea name="action-${i}" required>${escapeHtml(step.action)}</textarea></label><label><span>重复次数</span><input name="repeat-${i}" type="number" min="1" value="${Number(step.repeat || 1)}" required /></label><label class="field-wide"><span>动作 ${i + 1} 的预期（每行一条）</span><textarea name="expected-${i}">${escapeHtml((step.expected || []).join("\n"))}</textarea></label>`).join("")}
    ${(value.oracles || []).map((oracle, i) => `<label><span>断言 ${i + 1} 的观测对象</span><input name="subject-${i}" value="${escapeHtml(oracle.subject)}" required /></label><label><span>断言算子</span><input name="operator-${i}" value="${escapeHtml(oracle.operator)}" required /></label><label class="field-wide"><span>断言预期</span><input name="oracle-${i}" value="${escapeHtml(typeof oracle.expected === "string" ? oracle.expected : JSON.stringify(oracle.expected))}" /></label>`).join("")}
    <label class="field-wide"><span>修改原因</span><input name="reason" required /></label><p class="agent-validation-errors field-wide" data-editor-error></p>
    <div class="button-row field-wide"><button type="submit" class="primary-button">保存新版用例</button><button type="button" class="secondary-button" data-editor-close>取消</button></div></form>`;
  dialog.querySelector("[data-editor-close]").onclick = () => dialog.close();
  dialog.querySelector("form").onsubmit = async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const revised = structuredClone(value);
    revised.title = String(form.get("title")).trim(); revised.objective = String(form.get("objective")).trim();
    revised.preconditions.forEach((item, i) => { item.text = String(form.get(`precondition-${i}`)).trim(); });
    revised.steps.forEach((item, i) => {
      item.action = String(form.get(`action-${i}`)).trim(); item.repeat = Number(form.get(`repeat-${i}`));
      item.expected = String(form.get(`expected-${i}`)).split(/\r?\n/).map((text) => text.trim()).filter(Boolean);
    });
    revised.oracles.forEach((item, i) => {
      item.subject = String(form.get(`subject-${i}`)).trim(); item.operator = String(form.get(`operator-${i}`)).trim();
      const raw = String(form.get(`oracle-${i}`)).trim();
      const original = typeof item.expected === "string" ? item.expected : JSON.stringify(item.expected);
      if (raw !== original) { try { item.expected = JSON.parse(raw); } catch (_) { item.expected = raw; } }
    });
    const submit = event.target.querySelector('[type="submit"]'); submit.disabled = true;
    try {
      await getJson(`/api/test-design/cases/${encodeURIComponent(caseId)}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ case: revised, actor: "human", reason: String(form.get("reason")).trim() }) });
      await pollTestDesignJob(activeTestDesignJobId);
      if (lastAgentTask) renderGenerationTaskSummary(lastAgentTask);
      dialog.close();
    } catch (error) { dialog.querySelector("[data-editor-error]").textContent = error.message; }
    finally { submit.disabled = false; }
  };
  dialog.showModal();
}

function initializeGenerationWorkspace() {
  document.querySelectorAll("[data-generation-stage]").forEach((button) => button.addEventListener("click", () => setGenerationStage(button.dataset.generationStage)));
  document.querySelectorAll('[name="generation_input_mode"]').forEach((input) => input.addEventListener("change", applyGenerationInputMode));
  els.generationJobSelect.addEventListener("change", () => void selectGenerationJob(els.generationJobSelect.value).then(() => setGenerationStage("design")));
  els.generationTaskSelect.addEventListener("change", () => void selectGenerationTask(els.generationTaskSelect.value).catch((error) => alert(error.message)));
  document.querySelector("#generationTaskSummary").addEventListener("click", async (event) => {
    const source = event.target.closest("[data-generation-source]");
    if (!source) return;
    const sourceJobId = lastAgentTask?.result?.source_design?.source_job_id;
    if (sourceJobId) { await selectGenerationJob(sourceJobId); els.generationJobSelect.value = sourceJobId; setGenerationStage("design"); return; }
    const jobs = await getJson("/api/test-design/jobs?limit=100");
    const prefix = source.dataset.generationSource.split("-")[1];
    const job = jobs.find((item) => item.id.replaceAll("-", "").startsWith(prefix));
    if (!job) { alert("源生成任务不在最近历史中，请从生成历史中选择。"); return; }
    await selectGenerationJob(job.id); els.generationJobSelect.value = job.id; setGenerationStage("design");
  });
  applyGenerationInputMode();
  const location = parseViewHash();
  setGenerationStage(location.viewName === "agent" || location.params.get("stage") === "automation" ? "automation" : "design", false);
  void loadGenerationHistory(true);
}
