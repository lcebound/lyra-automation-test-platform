const API_BASE = "http://127.0.0.1:18080";

const API_ORIGIN =
  window.location.protocol !== "file:" && window.location.pathname.startsWith("/ui")
    ? window.location.origin
    : API_BASE;

const els = {
  refreshBtn: document.querySelector("#refreshBtn"),
  navItems: document.querySelectorAll("[data-view-target]"),
  views: document.querySelectorAll("[data-view]"),
  viewTitle: document.querySelector("#viewTitle"),
  viewSubtitle: document.querySelector("#viewSubtitle"),
  deviceList: document.querySelector("#deviceList"),
  deviceCount: document.querySelector("#deviceCount"),
  runList: document.querySelector("#runList"),
  executionJobList: document.querySelector("#executionJobList"),
  executionResourceList: document.querySelector("#executionResourceList"),
  executionTotalCount: document.querySelector("#executionTotalCount"),
  executionQueuedCount: document.querySelector("#executionQueuedCount"),
  executionRunningCount: document.querySelector("#executionRunningCount"),
  executionLeaseCount: document.querySelector("#executionLeaseCount"),
  executionRunDetail: document.querySelector("#executionRunDetail"),
  executionDetailState: document.querySelector("#executionDetailState"),
  investigationTotalCount: document.querySelector("#investigationTotalCount"),
  investigationActiveCount: document.querySelector("#investigationActiveCount"),
  investigationCompletedCount: document.querySelector("#investigationCompletedCount"),
  investigationInconclusiveCount: document.querySelector("#investigationInconclusiveCount"),
  investigationList: document.querySelector("#investigationList"),
  investigationDetail: document.querySelector("#investigationDetail"),
  investigationDetailState: document.querySelector("#investigationDetailState"),
  createInvestigationBtn: document.querySelector("#createInvestigationBtn"),
  form: document.querySelector("#runForm"),
  deviceIdInput: document.querySelector("#deviceIdInput"),
  runPlatformInput: document.querySelector("#runPlatformInput"),
  totalRuns: document.querySelector("#totalRuns"),
  passedRuns: document.querySelector("#passedRuns"),
  failedRuns: document.querySelector("#failedRuns"),
  skippedRuns: document.querySelector("#skippedRuns"),
  passRate: document.querySelector("#passRate"),
  projectName: document.querySelector("#projectName"),
  projectPackage: document.querySelector("#projectPackage"),
  projectApk: document.querySelector("#projectApk"),
  packageInput: document.querySelector("#packageInput"),
  mapInput: document.querySelector("#mapInput"),
  automationForm: document.querySelector("#automationForm"),
  suiteSelect: document.querySelector("#suiteSelect"),
  targetSelect: document.querySelector("#targetSelect"),
  runTestInput: document.querySelector("#runTestInput"),
  automationDeviceInput: document.querySelector("#automationDeviceInput"),
  automationPerfToolSelect: document.querySelector("#automationPerfToolSelect"),
  validateFilterBtn: document.querySelector("#validateFilterBtn"),
  filterValidationResult: document.querySelector("#filterValidationResult"),
  suiteDescription: document.querySelector("#suiteDescription"),
  automationRuns: document.querySelector("#automationRuns"),
  matrixForm: document.querySelector("#matrixForm"),
  editorMatrixForm: document.querySelector("#editorMatrixForm"),
  sceneLayerForm: document.querySelector("#sceneLayerForm"),
  sceneLayerCase: document.querySelector("#sceneLayerCase"),
  sceneLayerMap: document.querySelector("#sceneLayerMap"),
  sceneLayerStart: document.querySelector("#sceneLayerStart"),
  sceneLayerSubmitState: document.querySelector("#sceneLayerSubmitState"),
  sceneLayerProgress: document.querySelector("#sceneLayerProgress"),
  sceneLayerResult: document.querySelector("#sceneLayerResult"),
  buildGraphForm: document.querySelector("#buildGraphForm"),
  buildGraphTargetSelect: document.querySelector("#buildGraphTargetSelect"),
  buildGraphDeviceInput: document.querySelector("#buildGraphDeviceInput"),
  buildGraphRunTestInput: document.querySelector("#buildGraphRunTestInput"),
  buildGraphRuns: document.querySelector("#buildGraphRuns"),
  caseList: document.querySelector("#caseList"),
  caseRunList: document.querySelector("#caseRunList"),
  junitReportLink: document.querySelector("#junitReportLink"),
  caseMatrixRunBtn: document.querySelector("#caseMatrixRunBtn"),
  casePerfToolSelect: document.querySelector("#casePerfToolSelect"),
  casePerformanceOption: document.querySelector("#casePerformanceOption"),
  caseMinimalWorldNote: document.querySelector("#caseMinimalWorldNote"),
  caseAndroidInstallOption: document.querySelector("#caseAndroidInstallOption"),
  caseAndroidInstallNote: document.querySelector("#caseAndroidInstallNote"),
  caseInstallPolicySelect: document.querySelector("#caseInstallPolicySelect"),
  runBatchForm: document.querySelector("#runBatchForm"),
  runBatchPlatform: document.querySelector("#runBatchPlatform"),
  runBatchDevice: document.querySelector("#runBatchDevice"),
  runBatchInstallPolicyField: document.querySelector("#runBatchInstallPolicyField"),
  runBatchSelectedCount: document.querySelector("#runBatchSelectedCount"),
  runBatchCaseList: document.querySelector("#runBatchCaseList"),
  runBatchPreview: document.querySelector("#runBatchPreview"),
  runBatchPreviewBtn: document.querySelector("#runBatchPreviewBtn"),
  runBatchClearBtn: document.querySelector("#runBatchClearBtn"),
  runBatchHistory: document.querySelector("#runBatchHistory"),
  caseDetailDrawer: document.querySelector("#caseDetailDrawer"),
  caseDetailOverlay: document.querySelector("#caseDetailOverlay"),
  caseDetailContent: document.querySelector("#caseDetailContent"),
  closeCaseDetailBtn: document.querySelector("#closeCaseDetailBtn"),
  recordingForm: document.querySelector("#recordingForm"),
  recordingNameInput: document.querySelector("#recordingNameInput"),
  recordingDescriptionInput: document.querySelector("#recordingDescriptionInput"),
  recordingMapInput: document.querySelector("#recordingMapInput"),
  startRecordingBtn: document.querySelector("#startRecordingBtn"),
  stopRecordingBtn: document.querySelector("#stopRecordingBtn"),
  recordingState: document.querySelector("#recordingState"),
  recordingLibrary: document.querySelector("#recordingLibrary"),
  recordingSessions: document.querySelector("#recordingSessions"),
  recordingCaseDetail: document.querySelector("#recordingCaseDetail"),
  recordingCount: document.querySelector("#recordingCount"),
  timelineEditor: document.querySelector("#timelineEditor"),
  timelineTitle: document.querySelector("#timelineTitle"),
  timelineWarnings: document.querySelector("#timelineWarnings"),
  timelineRows: document.querySelector("#timelineRows"),
  closeTimelineBtn: document.querySelector("#closeTimelineBtn"),
  recompileTimelineBtn: document.querySelector("#recompileTimelineBtn"),
  addWaitActionBtn: document.querySelector("#addWaitActionBtn"),
  addCheckpointActionBtn: document.querySelector("#addCheckpointActionBtn"),
  saveTimelineBtn: document.querySelector("#saveTimelineBtn"),
  generationJobSelect: document.querySelector("#generationJobSelect"),
  generationTaskSelect: document.querySelector("#generationTaskSelect"),
  agentTaskDetail: document.querySelector("#agentTaskDetail"),
  agentDraftList: document.querySelector("#agentDraftList"),
  testDesignForm: document.querySelector("#testDesignForm"),
  testDesignTitleInput: document.querySelector("#testDesignTitleInput"),
  testDesignContentInput: document.querySelector("#testDesignContentInput"),
  testDesignGameIdInput: document.querySelector("#testDesignGameIdInput"),
  testDesignGameVersionInput: document.querySelector("#testDesignGameVersionInput"),
  testDesignGameModeInput: document.querySelector("#testDesignGameModeInput"),
  testDesignRuleSourceInput: document.querySelector("#testDesignRuleSourceInput"),
  testDesignRulesInput: document.querySelector("#testDesignRulesInput"),
  testDesignRulesConfirmedInput: document.querySelector("#testDesignRulesConfirmedInput"),
  testDesignPlatformInput: document.querySelector("#testDesignPlatformInput"),
  testDesignConcurrencyInput: document.querySelector("#testDesignConcurrencyInput"),
  testDesignTokenBudgetInput: document.querySelector("#testDesignTokenBudgetInput"),
  testDesignDurationInput: document.querySelector("#testDesignDurationInput"),
  testDesignReviewerInput: document.querySelector("#testDesignReviewerInput"),
  testDesignProviderInput: document.querySelector("#testDesignProviderInput"),
  testDesignModelInput: document.querySelector("#testDesignModelInput"),
  testDesignThinkingInput: document.querySelector("#testDesignThinkingInput"),
  testDesignBaseUrlInput: document.querySelector("#testDesignBaseUrlInput"),
  testDesignApiKeyInput: document.querySelector("#testDesignApiKeyInput"),
  testDesignGenerateBtn: document.querySelector("#testDesignGenerateBtn"),
  testDesignJobStatus: document.querySelector("#testDesignJobStatus"),
  testDesignProgress: document.querySelector("#testDesignProgress"),
  testDesignConfirmations: document.querySelector("#testDesignConfirmations"),
  testDesignResults: document.querySelector("#testDesignResults"),
  ciPipelineList: document.querySelector("#ciPipelineList"),
  ciPipelineDetail: document.querySelector("#ciPipelineDetail"),
  ciPlanList: document.querySelector("#ciPlanList"),
  ciPipelineCount: document.querySelector("#ciPipelineCount"),
  ciPassedCount: document.querySelector("#ciPassedCount"),
  ciFailedCount: document.querySelector("#ciFailedCount"),
  ciLeaseCount: document.querySelector("#ciLeaseCount"),
  ciTriggerForm: document.querySelector("#ciTriggerForm"),
  ciTestPlanSelect: document.querySelector("#ciTestPlanSelect"),
  ciDeviceInput: document.querySelector("#ciDeviceInput"),
  ciTriggerResult: document.querySelector("#ciTriggerResult"),
  performanceDiagnosisForm: document.querySelector("#performanceDiagnosisForm"),
  performanceDiagnosisCase: document.querySelector("#performanceDiagnosisCase"),
  performanceDiagnosisPlatform: document.querySelector("#performanceDiagnosisPlatform"),
  performanceDiagnosisDevice: document.querySelector("#performanceDiagnosisDevice"),
  performanceDiagnosisTargetFps: document.querySelector("#performanceDiagnosisTargetFps"),
  performanceDiagnosisTool: document.querySelector("#performanceDiagnosisTool"),
  performanceDiagnosisStart: document.querySelector("#performanceDiagnosisStart"),
  performanceDiagnosisResult: document.querySelector("#performanceDiagnosisResult"),
  performanceDiagnosisQuality: document.querySelector("#performanceDiagnosisQuality"),
  performanceDiagnosisDetail: document.querySelector("#performanceDiagnosisDetail"),
  performanceDiagnosisCount: document.querySelector("#performanceDiagnosisCount"),
  performanceDiagnosisList: document.querySelector("#performanceDiagnosisList"),
  performanceFaultForm: document.querySelector("#performanceFaultForm"),
  performanceFaultPlatform: document.querySelector("#performanceFaultPlatform"),
  performanceFaultDevice: document.querySelector("#performanceFaultDevice"),
  performanceFaultSeed: document.querySelector("#performanceFaultSeed"),
  performanceFaultControl: document.querySelector("#performanceFaultControl"),
  performanceFaultRecording: document.querySelector("#performanceFaultRecording"),
  performanceFaultScenario: document.querySelector("#performanceFaultScenario"),
  performanceFaultQuality: document.querySelector("#performanceFaultQuality"),
  performanceFaultBudget: document.querySelector("#performanceFaultBudget"),
  performanceFaultBaselineTimeout: document.querySelector("#performanceFaultBaselineTimeout"),
  performanceFaultDataset: document.querySelector("#performanceFaultDataset"),
  performanceFaultBuild: document.querySelector("#performanceFaultBuild"),
  performanceFaultReferenceControl: document.querySelector("#performanceFaultReferenceControl"),
  performanceFaultBaselineTitle: document.querySelector("#performanceFaultBaselineTitle"),
  performanceFaultBaselineDetail: document.querySelector("#performanceFaultBaselineDetail"),
  performanceFaultType: document.querySelector("#performanceFaultType"),
  performanceFaultPattern: document.querySelector("#performanceFaultPattern"),
  performanceFaultDuration: document.querySelector("#performanceFaultDuration"),
  performanceFaultIntensity: document.querySelector("#performanceFaultIntensity"),
  performanceFaultAsset: document.querySelector("#performanceFaultAsset"),
  performanceFaultWorkload: document.querySelector("#performanceFaultWorkload"),
  performanceFaultCreateResult: document.querySelector("#performanceFaultCreateResult"),
  performanceFaultRunList: document.querySelector("#performanceFaultRunList"),
  chaosGeneratorForm: document.querySelector("#chaosGeneratorForm"),
  chaosTopology: document.querySelector("#chaosTopology"),
  chaosBusinessProfile: document.querySelector("#chaosBusinessProfile"),
  chaosAndroidDevice: document.querySelector("#chaosAndroidDevice"),
  chaosAndroidDeviceField: document.querySelector("#chaosAndroidDeviceField"),
  chaosAndroidDevices: document.querySelector("#chaosAndroidDevices"),
  chaosTopologyHint: document.querySelector("#chaosTopologyHint"),
  chaosRecording: document.querySelector("#chaosRecording"),
  chaosSeed: document.querySelector("#chaosSeed"),
  chaosMap: document.querySelector("#chaosMap"),
  chaosBehaviorTimeline: document.querySelector("#chaosBehaviorTimeline"),
  chaosWindowDuration: document.querySelector("#chaosWindowDuration"),
  chaosWindowRecovery: document.querySelector("#chaosWindowRecovery"),
  chaosFaultChain: document.querySelector("#chaosFaultChain"),
  chaosFaultChainSummary: document.querySelector("#chaosFaultChainSummary"),
  chaosAddFaultBtn: document.querySelector("#chaosAddFaultBtn"),
  chaosCaseJson: document.querySelector("#chaosCaseJson"),
  chaosPreviewBtn: document.querySelector("#chaosPreviewBtn"),
  chaosPreflightBtn: document.querySelector("#chaosPreflightBtn"),
  chaosRunBtn: document.querySelector("#chaosRunBtn"),
  chaosBuilderStatus: document.querySelector("#chaosBuilderStatus"),
  chaosPlanPreview: document.querySelector("#chaosPlanPreview"),
  chaosRunCount: document.querySelector("#chaosRunCount"),
  chaosToggleRuns: document.querySelector("#chaosToggleRuns"),
  chaosRunList: document.querySelector("#chaosRunList"),
  chaosRunStatusFilter: document.querySelector("#chaosRunStatusFilter"),
  chaosCompareRunsBtn: document.querySelector("#chaosCompareRunsBtn"),
  chaosRunComparison: document.querySelector("#chaosRunComparison"),
  chaosExperimentCount: document.querySelector("#chaosExperimentCount"),
  chaosExperimentName: document.querySelector("#chaosExperimentName"),
  chaosExperimentOwner: document.querySelector("#chaosExperimentOwner"),
  chaosExperimentTags: document.querySelector("#chaosExperimentTags"),
  chaosSaveExperimentBtn: document.querySelector("#chaosSaveExperimentBtn"),
  chaosSaveExperimentVersionBtn: document.querySelector("#chaosSaveExperimentVersionBtn"),
  chaosExperimentList: document.querySelector("#chaosExperimentList"),
  chaosRunCampaignBtn: document.querySelector("#chaosRunCampaignBtn"),
  loadTestForm: document.querySelector("#loadTestForm"),
  loadTestName: document.querySelector("#loadTestName"),
  loadTestExecutor: document.querySelector("#loadTestExecutor"),
  loadTestDispatch: document.querySelector("#loadTestDispatch"),
  loadTestBehavior: document.querySelector("#loadTestBehavior"),
  loadTestCombatRatioField: document.querySelector("#loadTestCombatRatioField"),
  loadTestAutonomousFields: document.querySelector("#loadTestAutonomousFields"),
  loadTestCombatDistance: document.querySelector("#loadTestCombatDistance"),
  loadTestFireInterval: document.querySelector("#loadTestFireInterval"),
  loadTestCombatRatio: document.querySelector("#loadTestCombatRatio"),
  loadTestMaxUsers: document.querySelector("#loadTestMaxUsers"),
  loadTestServer: document.querySelector("#loadTestServer"),
  loadTestMap: document.querySelector("#loadTestMap"),
  loadTestTopologyMode: document.querySelector("#loadTestTopologyMode"),
  loadTestLaunchServers: document.querySelector("#loadTestLaunchServers"),
  loadTestExternalFields: document.querySelector("#loadTestExternalFields"),
  loadTestManagedFields: document.querySelector("#loadTestManagedFields"),
  loadTestRoomCount: document.querySelector("#loadTestRoomCount"),
  loadTestRoomLimit: document.querySelector("#loadTestRoomLimit"),
  loadTestNativeBots: document.querySelector("#loadTestNativeBots"),
  loadTestBasePort: document.querySelector("#loadTestBasePort"),
  loadTestSeed: document.querySelector("#loadTestSeed"),
  loadTestPhaseEditor: document.querySelector("#loadTestPhaseEditor"),
  loadTestPhaseRows: document.querySelector("#loadTestPhaseRows"),
  loadTestAddPhase: document.querySelector("#loadTestAddPhase"),
  loadTestMaxUsersHint: document.querySelector("#loadTestMaxUsersHint"),
  loadTestLiveSummary: document.querySelector("#loadTestLiveSummary"),
  loadTestP95: document.querySelector("#loadTestP95"),
  loadTestSuccessRate: document.querySelector("#loadTestSuccessRate"),
  loadTestExecute: document.querySelector("#loadTestExecute"),
  loadTestValidateBtn: document.querySelector("#loadTestValidateBtn"),
  loadTestBuilderStatus: document.querySelector("#loadTestBuilderStatus"),
  loadTestRunCount: document.querySelector("#loadTestRunCount"),
  loadTestRunList: document.querySelector("#loadTestRunList"),
  loadTestEnvironmentStatus: document.querySelector("#loadTestEnvironmentStatus"),
  loadTestEnvironmentChecks: document.querySelector("#loadTestEnvironmentChecks"),
  loadTestEnvironmentRefresh: document.querySelector("#loadTestEnvironmentRefresh"),
  loadTestConnectivityBtn: document.querySelector("#loadTestConnectivityBtn"),
  loadTestCapacityBtn: document.querySelector("#loadTestCapacityBtn"),
  loadTestRampPreview: document.querySelector("#loadTestRampPreview"),
};

const viewMeta = {
  overview: ["概览", "设备、项目配置和近期质量状态一目了然。"],
  execution: ["执行监控", "集中查看测试用例状态、完整结果、性能图表和执行资源。"],
  recorder: ["操作录制", "录制 Windows Lyra 游戏动作，编辑时间轴并预检跨端回放。"],
  "test-generation": ["测试用例生成", "从需求生成、用例评审到自动化实现和执行验证。"],
  investigations: ["Agent 调查", "查看异常调查、补证复测、证据声明、限制和只读报告投影。"],
  cases: ["用例执行", "筛选并运行 CQTest、自动化测试和录制回放，快速查看本次执行摘要。"],
  "load-testing": ["服务器压测", "用 BotClient 代理玩家，执行阶梯加压并评估服务端安全容量。"],
  chaos: ["混沌测试", "生成客户端—服务端网络用例，执行故障注入、自动恢复和业务断言。"],
  ci: ["持续集成", "管理构建产物、设备部署、测试计划、BuildGraph 和质量门禁。"],
  performance: ["性能诊断", "分析真实场景的帧率、长帧、线程、GPU、内存、温度和网络，定位主要瓶颈。"],
  "scene-layers": ["场景分层", "在相同 Development Client 回放中逐层关闭场景内容，定量比较 Base、Cube 和 FX 的运行时性能开销。"],
};

let suites = [];
let targets = [];
let projectMaps = [];
let selectedDeviceId = "";
let activeRecordingId = "";
let selectedRecordingId = "";
let latestRecordings = [];
let activeTimelineRecordingId = "";
let activeTimelineActions = [];
let chaosRunsExpanded = false;
let caseRunPage = 1;
let caseRunPageSize = 10;
let refreshTimer = null;
let latestTestCases = [];
let selectedBatchCases = [];
let latestRunBatches = [];
let draggedBatchCaseId = "";
let latestCaseRuns = [];
let latestExecutionJobs = [];
let latestInvestigations = [];
let activeInvestigationId = "";
let activeCaseRunId = sessionStorage.getItem("lyra.currentCaseRunId") || "";
let activeExecutionRunId = "";
let caseCategories = [];
let activeCaseCategory = "all";
let activeCasePlatform = "all";
let activeCaseStatus = "all";
let activeCaseQuery = "";
let activeCaseDetailId = "";
let latestCiPipelines = [];
let latestPerformanceFaultRuns = [];
let latestPerformanceDiagnoses = [];
let latestChaosRuns = [];
let latestChaosExperiments = [];
let activeChaosExperimentId = "";
let latestLoadTestRuns = [];
let loadEnvironment = null;
let loadEnvironmentGeneration = 0;
let loadEnvironmentTimer = null;
let loadSubmissionBusy = false;
let latestAutomationRuns = [];
let activeSceneLayerMatrixId = localStorage.getItem("lyra.sceneLayerMatrixId") || "";
let activePerformanceDiagnosisRunId = "";
let activeCiPipelineId = "";
let lastAgentTask = null;
let agentProgressPollTimer = null;
let agentProgressTaskId = "";
let agentProgressStartedAt = 0;
let agentProgressRequestToken = 0;
let agentProgressMode = "testspec";
let activeTestDesignJobId = "";
let testDesignPollTimer = null;
let latestTestDesignCases = [];
let latestTestDesignReviewIssues = [];

const LOCAL_WINDOWS_CLIENT_ID = "local-windows-client";
const LOCAL_WINDOWS_SERVER_ID = "local-windows-server";
const AGENT_LLM_CONFIG_KEY = "lyraTestAgent.llmConfig";
let runtimeAgentApiKey = "";
const getJson = (path, options) =>
  window.LyraApiClient.requestJson(
    API_ORIGIN,
    path,
    options,
  );
const AGENT_LLM_PROVIDER_PRESETS = {
  qwen: {
    label: "Qwen / 通义千问",
    model: "qwen-plus",
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
  },
  deepseek: {
    label: "DeepSeek",
    model: "deepseek-v4-pro",
    base_url: "https://api.deepseek.com",
  },
  zhipu: {
    label: "智谱 GLM",
    model: "glm-4-plus",
    base_url: "https://open.bigmodel.cn/api/paas/v4",
  },
  moonshot: {
    label: "Moonshot / Kimi",
    model: "kimi-k2-0711-preview",
    base_url: "https://api.moonshot.cn/v1",
  },
  doubao: {
    label: "火山方舟 / 豆包",
    model: "doubao-seed-1-6",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
  },
  baichuan: {
    label: "百川",
    model: "Baichuan4-Turbo",
    base_url: "https://api.baichuan-ai.com/v1",
  },
  hunyuan: {
    label: "腾讯混元",
    model: "hunyuan-turbos-latest",
    base_url: "https://api.hunyuan.cloud.tencent.com/v1",
  },
  openai: {
    label: "OpenAI",
    model: "gpt-5",
    base_url: "https://api.openai.com/v1",
  },
  compatible: {
    label: "自定义兼容 OpenAI",
    model: "",
    base_url: "",
  },
};

if (els.junitReportLink) {
  els.junitReportLink.href = `${API_ORIGIN}/api/test-case-runs/junit.xml`;
}

function loadAgentLlmConfig() {
  try {
    const raw = localStorage.getItem(AGENT_LLM_CONFIG_KEY);
    const config = raw ? JSON.parse(raw) : {};
    // Older versions persisted the secret. Remove it as soon as it is encountered.
    if (config.api_key) {
      delete config.api_key;
      localStorage.setItem(AGENT_LLM_CONFIG_KEY, JSON.stringify(config));
    }
    return config;
  } catch {
    return {};
  }
}

function saveAgentLlmConfig(config) {
  const { api_key: _secret, ...safeConfig } = config;
  localStorage.setItem(AGENT_LLM_CONFIG_KEY, JSON.stringify(safeConfig));
}

function maskSecret(value) {
  if (!value) {
    return "未配置";
  }
  if (value.length <= 8) {
    return "已配置";
  }
  return `${value.slice(0, 4)}...${value.slice(-4)}`;
}

function readAgentLlmConfigFromForm() {
  return readTestDesignLlmConfig();
}

function applyAgentLlmConfig(config) {
  runtimeAgentApiKey = config.api_key || runtimeAgentApiKey;
  applyTestDesignLlmConfig(config);
}

function persistAgentLlmConfig() {
  const config = readAgentLlmConfigFromForm();
  saveAgentLlmConfig(config);
  applyAgentLlmConfig(config);
  return config;
}

function applyAgentProviderPreset() {
  const provider = els.testDesignProviderInput?.value || "qwen";
  const preset = AGENT_LLM_PROVIDER_PRESETS[provider] || AGENT_LLM_PROVIDER_PRESETS.qwen;
  if (els.testDesignModelInput && preset.model) {
    els.testDesignModelInput.value = preset.model;
  }
  if (els.testDesignBaseUrlInput && provider !== "compatible") {
    els.testDesignBaseUrlInput.value = preset.base_url;
  }
  persistAgentLlmConfig();
}


function ensureCaseFilterControls() {
  const casePanel = document.querySelector(".case-panel");
  if (!casePanel || document.querySelector("#caseCategoryFilter")) {
    return;
  }
  const controls = document.createElement("div");
  controls.className = "case-filter-bar";
  controls.innerHTML = `
    <label>
      <span>用例分类</span>
      <select id="caseCategoryFilter">
        <option value="all">全部分类</option>
      </select>
    </label>
    <label>
      <span>运行平台</span>
      <select id="casePlatformFilter">
        <option value="all">全部平台</option>
        <option value="android">Android</option>
        <option value="windows_client">Windows Client</option>
        <option value="windows_server">Windows Server 联机</option>
      </select>
    </label>
    <label>
      <span>用例状态</span>
      <select id="caseStatusFilter">
        <option value="all">全部状态</option>
        <option value="ready">可运行</option>
        <option value="draft">草稿</option>
        <option value="needs_repackaging">待重新打包</option>
        <option value="skipped">跳过</option>
      </select>
    </label>
    <label>
      <span>关键词</span>
      <input id="caseSearchInput" type="search" placeholder="名称、描述、标签" />
    </label>
  `;
  casePanel.insertBefore(controls, els.caseList);
  const summary = document.createElement("div");
  summary.id = "caseFilterSummary";
  summary.className = "case-filter-summary";
  casePanel.insertBefore(summary, els.caseList);
  els.caseCategoryFilter = document.querySelector("#caseCategoryFilter");
  els.casePlatformFilter = document.querySelector("#casePlatformFilter");
  els.caseStatusFilter = document.querySelector("#caseStatusFilter");
  els.caseSearchInput = document.querySelector("#caseSearchInput");
  els.caseFilterSummary = document.querySelector("#caseFilterSummary");
  els.caseCategoryFilter.addEventListener("change", () => {
    activeCaseCategory = els.caseCategoryFilter.value || "all";
    updateCaseCapabilityOptions();
    renderCases(latestTestCases);
  });
  els.casePlatformFilter.addEventListener("change", () => {
    activeCasePlatform = els.casePlatformFilter.value || "all";
    updateCasePlatformOptions();
    renderCases(latestTestCases);
  });
  els.caseStatusFilter.addEventListener("change", () => {
    activeCaseStatus = els.caseStatusFilter.value || "all";
    renderCases(latestTestCases);
  });
  els.caseSearchInput.addEventListener("input", () => {
    activeCaseQuery = els.caseSearchInput.value.trim().toLowerCase();
    renderCases(latestTestCases);
  });
}

function updateCasePlatformOptions() {
  const hideAndroidOptions = activeCaseCategory === "basic" || activeCasePlatform === "windows_client" || activeCasePlatform === "windows_server";
  if (els.caseAndroidInstallOption) els.caseAndroidInstallOption.hidden = hideAndroidOptions;
  if (els.caseAndroidInstallNote) els.caseAndroidInstallNote.hidden = hideAndroidOptions;
}

function updateCaseCapabilityOptions() {
  const minimalWorldOnly = activeCaseCategory === "basic";
  if (els.casePerformanceOption) els.casePerformanceOption.hidden = minimalWorldOnly;
  if (els.caseMinimalWorldNote) els.caseMinimalWorldNote.hidden = !minimalWorldOnly;
  if (minimalWorldOnly && els.casePerfToolSelect) {
    els.casePerfToolSelect.dataset.previousValue = els.casePerfToolSelect.value;
    els.casePerfToolSelect.value = "none";
  } else if (els.casePerfToolSelect?.dataset.previousValue) {
    els.casePerfToolSelect.value = els.casePerfToolSelect.dataset.previousValue;
    delete els.casePerfToolSelect.dataset.previousValue;
  }
  updateCasePlatformOptions();
}

function ensureCaseDetailDrawer() {
  if (document.querySelector("#caseDetailDrawer")) {
    els.caseDetailDrawer = document.querySelector("#caseDetailDrawer");
    els.caseDetailOverlay = document.querySelector("#caseDetailOverlay");
    els.caseDetailContent = document.querySelector("#caseDetailContent");
    els.closeCaseDetailBtn = document.querySelector("#closeCaseDetailBtn");
    return;
  }
  const overlay = document.createElement("div");
  overlay.id = "caseDetailOverlay";
  overlay.className = "drawer-overlay";
  overlay.hidden = true;
  const drawer = document.createElement("aside");
  drawer.id = "caseDetailDrawer";
  drawer.className = "case-detail-drawer";
  drawer.setAttribute("aria-label", "测试用例详情");
  drawer.hidden = true;
  drawer.innerHTML = `
    <div class="drawer-head">
      <div>
        <p class="section-kicker">用例详情</p>
        <h2>用例详情</h2>
      </div>
      <button id="closeCaseDetailBtn" class="secondary-button icon-button" type="button" aria-label="关闭">×</button>
    </div>
    <div id="caseDetailContent" class="case-detail-content">
      <p class="step">选择一个测试用例查看详情。</p>
    </div>
  `;
  document.body.append(overlay, drawer);
  els.caseDetailDrawer = drawer;
  els.caseDetailOverlay = overlay;
  els.caseDetailContent = drawer.querySelector("#caseDetailContent");
  els.closeCaseDetailBtn = drawer.querySelector("#closeCaseDetailBtn");
  els.closeCaseDetailBtn.addEventListener("click", closeCaseDetailDrawer);
  els.caseDetailOverlay.addEventListener("click", closeCaseDetailDrawer);
}

function switchView(viewName) {
  if (["agent", "test-design"].includes(viewName)) {
    setGenerationStage(viewName === "agent" ? "automation" : "design", false);
    viewName = "test-generation";
  }
  els.navItems.forEach((item) => item.classList.toggle("active", item.dataset.viewTarget === viewName));
  els.views.forEach((view) => view.classList.toggle("active", view.dataset.view === viewName));
  const [title, subtitle] = viewMeta[viewName] || viewMeta.overview;
  els.viewTitle.textContent = title;
  els.viewSubtitle.textContent = subtitle;
}

function parseViewHash() {
  const raw = window.location.hash.slice(1);
  const [viewName, query = ""] = raw.split("?", 2);
  return { viewName, params: new URLSearchParams(query) };
}

function rememberCurrentCaseRun(runId) {
  activeCaseRunId = runId || "";
  if (activeCaseRunId) {
    sessionStorage.setItem("lyra.currentCaseRunId", activeCaseRunId);
  } else {
    sessionStorage.removeItem("lyra.currentCaseRunId");
  }
}

function executionRunIdForJob(job) {
  return job?.kind === "test_case_run" ? String(job.payload?.run_id || "") : "";
}

function navigateToExecutionRun(runId) {
  if (!runId) return;
  activeExecutionRunId = runId;
  switchView("execution");
  window.history.replaceState(null, "", `#execution?run=${encodeURIComponent(runId)}`);
  renderExecutionRunSelection();
  document.querySelector(".execution-detail-panel")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function statusClass(status) {
  const normalized = String(status || "").toLowerCase();
  if (normalized === "pass") return "passed";
  if (normalized === "fail") return "failed";
  if (normalized === "review") return "pending";
  if (["unavailable", "not_applicable"].includes(normalized)) return "skipped";
  return [
    "passed",
    "failed",
    "skipped",
    "running",
    "queued",
    "dry_run",
    "ready",
    "draft",
    "saved",
    "recording",
    "completed",
    "completed_unverified",
    "valid",
    "invalid_environment",
    "inconclusive",
    "promoted",
    "needs_confirmation",
    "validation_failed",
    "implementation_required",
    "implementation_generated",
    "implementation_draft",
    "implementation_blocked",
    "needs_repackaging",
    "canceled",
    "pending",
    "testspec_generating",
    "testspec_review_required",
    "testspec_approved",
    "evidence_planning",
    "exploration_required",
    "exploring",
    "plan_ready",
    "capability_gap",
    "code_generating",
    "patch_review_required",
    "patch_approved",
    "building",
    "running_test",
    "cancelled",
  ].includes(normalized)
    ? normalized
    : "queued";
}

function statusText(status) {
  const normalized = String(status || "").toLowerCase();
  const labels = {
    passed: "通过",
    failed: "失败",
    skipped: "跳过",
    found: "已发现",
    not_found: "未发现",
    not_run: "未执行",
    running: "运行中",
    queued: "排队",
    dispatch_pending: "等待节点接管",
    recovering: "设备隔离恢复中",
    operation_queued: "后台排队中",
    waiting_case_review: "等待用例评审",
    case_design_completed: "用例评审完成",
    waiting_requirement_confirmation: "等待需求确认",
    partial_success: "部分完成",
    human_approved: "已批准",
    ai_reviewed: "已审查",
    needs_revision: "待修改",
    dry_run: "预演",
    ready: "可运行",
    draft: "草稿",
    executable: "可实现",
    blocked: "阻塞",
    saved: "已保存",
    recording: "录制中",
    completed: "已完成",
    completed_unverified: "已生成·未验证",
    promoted: "已入库",
    needs_confirmation: "待确认",
    validation_failed: "校验失败",
    generation_failed: "生成校验失败",
    implementation_required: "待实现",
    implementation_generated: "待验证",
    needs_repackaging: "待重新打包",
    canceled: "已取消",
    pending: "待执行",
    not_requested: "未请求",
    planned: "已计划",
    created: "已创建",
    testspec_generating: "生成测试规格",
    testspec_review_required: "待审测试规格",
    testspec_approved: "测试规格已确认",
    evidence_planning: "构建能力证据",
    exploration_required: "等待探索实现",
    exploring: "探索实现路径",
    plan_ready: "实现计划已就绪",
    capability_gap: "能力缺口",
    code_generating: "生成代码",
    implementation_draft: "实现草稿",
    implementation_blocked: "实现阻塞",
    patch_review_required: "待审代码补丁",
    patch_approved: "代码补丁已确认",
    building: "编译中",
    running_test: "执行测试",
    cancelled: "已取消",
    recovering: "恢复确认中",
  };
  return labels[normalized] || "未知状态";
}

function patchGuardStatusText(status) {
  const labels = {
    pass: "通过",
    fail: "未通过",
    unknown: "未知",
  };
  return labels[String(status || "unknown").toLowerCase()] || "未知";
}

function agentToolNameText(name) {
  const labels = {
    test_retriever: "相似测试检索",
    symbol_lookup: "源码符号检索",
    context_builder: "整理生成上下文",
    llm_testspec_planner: "LLM 规划测试规格",
    implementation_plan: "规划 CQTest 实现",
    refresh_generation_grounding: "刷新生成证据",
    llm_new_implementation: "验证探索实现",
    generate_testspec: "生成测试规格",
    cqtest_generator: "生成 CQTest 补丁",
    patch_guard: "PatchGuard 检查",
    ue_test_runner: "生成执行计划",
  };
  return labels[name] || name;
}

function agentTraceNameText(name) {
  const labels = {
    start: "接收需求",
    validate_indexes: "检查索引",
    retrieve_similar_tests: "检索参考测试",
    search_related_sources: "检索源码符号",
    build_planner_context: "整理规划上下文",
    plan_testspec: "规划测试规格",
    expand_requirement_sources: "按需求补充源码证据",
    guardrail_review: "规格护栏审查",
    human_testspec_review: "等待人工审查",
    implementation_plan: "规划 CQTest 实现",
    generate_patch: "生成代码补丁",
    patch_guard: "代码改动审查",
    failed: "流程失败",
  };
  return labels[name] || name;
}

const AGENT_TESTSPEC_PROGRESS_STEPS = [
  { trace: "start", label: "接收需求", detail: "创建 Agent 任务并整理目标平台" },
  { trace: "validate_indexes", label: "检查索引", detail: "确认 Lyra 项目和检索索引可用" },
  { trace: "retrieve_similar_tests", label: "检索参考测试", detail: "查找相似用例和 CQTest 实现" },
  { trace: "search_related_sources", label: "检索 Lyra 源码", detail: "查找相关类型、函数和模块" },
  { trace: "build_planner_context", label: "整理规划上下文", detail: "压缩需求、参考实现和 API 约束" },
  { trace: "plan_testspec", label: "生成测试规格", detail: "生成 Arrange / Act / Assert 结构" },
  { trace: "expand_requirement_sources", label: "补充需求证据", detail: "按每项 Act / Assert 二次检索类型和函数" },
  { trace: "guardrail_review", label: "执行规格审查", detail: "检查需求覆盖率和禁止行为" },
];

const AGENT_TESTSPEC_TERMINAL_STATES = new Set([
  "TESTSPEC_REVIEW_REQUIRED",
  "FAILED",
  "CANCELLED",
]);

const AGENT_CODE_PROGRESS_STEPS = [
  { trace: "implementation_plan", label: "构建证据执行图", detail: "绑定需求、源码能力、参考证据和未解决缺口" },
  { trace: "llm_new_implementation", label: "探索或组合实现", detail: "在已验证 API 范围内组合并验证新的实现路径" },
  { trace: "generate_cqtest", label: "生成测试代码", detail: "生成 CQTest 文件和候选补丁" },
  { trace: "patch_guard", label: "执行代码审查", detail: "检查修改范围、占位断言和补丁结构" },
];

const AGENT_CODE_TERMINAL_STATES = new Set([
  "PATCH_REVIEW_REQUIRED",
  "IMPLEMENTATION_BLOCKED",
  "IMPLEMENTATION_DRAFT",
  "EXPLORATION_REQUIRED",
  "PLAN_READY",
  "CAPABILITY_GAP",
  "FAILED",
  "CANCELLED",
]);

function ensureAgentProgressModal() {
  if (document.querySelector("#agentProgressModal")) {
    return;
  }
  const modal = document.createElement("div");
  modal.id = "agentProgressModal";
  modal.className = "agent-progress-modal";
  modal.hidden = true;
  modal.innerHTML = `
    <section class="agent-progress-dialog" role="dialog" aria-modal="true" aria-labelledby="agentProgressTitle">
      <div class="agent-progress-head">
        <div>
          <p class="section-kicker">AGENT WORKFLOW</p>
          <h2 id="agentProgressTitle">正在生成测试规格</h2>
        </div>
        <button class="secondary-button icon-button" type="button" data-agent-progress-close aria-label="关闭">×</button>
      </div>
      <div class="agent-progress-summary">
        <span id="agentProgressStatus" class="status running">准备中</span>
        <span id="agentProgressMessage">正在创建生成任务...</span>
      </div>
      <div id="agentProgressBar" class="agent-progress-track" role="progressbar" aria-label="Agent 生成进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
        <span></span>
      </div>
      <div id="agentProgressPercent" class="agent-progress-percent">0%</div>
      <ol id="agentProgressSteps" class="agent-progress-steps"></ol>
      <div class="agent-progress-footer">
        <span id="agentProgressElapsed" class="meta-line">已用时 0 秒</span>
        <button class="secondary-button" type="button" data-agent-progress-close>后台运行</button>
      </div>
    </section>
  `;
  modal.addEventListener("click", (event) => {
    if (event.target === modal || event.target.closest("[data-agent-progress-close]")) {
      closeAgentProgressModal();
    }
  });
  document.body.append(modal);
}

function openAgentProgressModal() {
  ensureAgentProgressModal();
  const modal = document.querySelector("#agentProgressModal");
  modal.hidden = false;
  document.body.classList.add("agent-progress-open");
  requestAnimationFrame(() => modal.classList.add("open"));
}

function closeAgentProgressModal() {
  const modal = document.querySelector("#agentProgressModal");
  if (!modal) return;
  modal.classList.remove("open");
  document.body.classList.remove("agent-progress-open");
  setTimeout(() => {
    modal.hidden = true;
  }, 160);
}

function latestAgentTraceStatuses(task) {
  const statuses = new Map();
  (task?.result?.workflow_trace || []).forEach((step) => {
    statuses.set(step.name, step);
  });
  return statuses;
}

function renderAgentProgress(response, errorMessage = "") {
  ensureAgentProgressModal();
  const task = response?.task;
  const isCodeGeneration = agentProgressMode === "code";
  const progressSteps = isCodeGeneration ? AGENT_CODE_PROGRESS_STEPS : AGENT_TESTSPEC_PROGRESS_STEPS;
  const status = task?.status || (isCodeGeneration ? "CODE_GENERATING" : "TESTSPEC_GENERATING");
  const traces = latestAgentTraceStatuses(task);
  const failedTrace = [...traces.values()].find((step) => String(step.status).toLowerCase() === "failed");
  const failedStatuses = isCodeGeneration
    ? ["FAILED", "IMPLEMENTATION_BLOCKED", "IMPLEMENTATION_DRAFT", "CANCELLED"]
    : ["FAILED", "CANCELLED"];
  const isFailed = Boolean(errorMessage || failedStatuses.includes(status) || failedTrace);
  const isReviewReady = status === (isCodeGeneration ? "PATCH_REVIEW_REQUIRED" : "TESTSPEC_REVIEW_REQUIRED");
  const completedCount = progressSteps.filter((step) => {
    const value = String(traces.get(step.trace)?.status || "").toLowerCase();
    return ["completed", "passed", "pass", "executable"].includes(value);
  }).length;
  const hasActiveStep = progressSteps.some(
    (step) => String(traces.get(step.trace)?.status || "").toLowerCase() === "active",
  );
  const percent = isReviewReady
    ? 100
    : Math.min(96, Math.round(((completedCount + (hasActiveStep ? 0.35 : 0)) / progressSteps.length) * 100));
  const activeStep = progressSteps.find(
    (step) => String(traces.get(step.trace)?.status || "").toLowerCase() === "active",
  ) || progressSteps.find((step) => !traces.has(step.trace));
  const message = errorMessage
    || failedTrace?.summary
    || (isReviewReady
      ? (isCodeGeneration ? "测试代码已生成，请检查补丁和 PatchGuard 结果。" : "测试规格已生成，请关闭窗口后进行人工审查。")
      : activeStep?.detail)
    || response?.message
    || task?.summary
    || (isCodeGeneration ? "正在准备测试代码生成..." : "正在创建生成任务...");

  const title = document.querySelector("#agentProgressTitle");
  const statusBadge = document.querySelector("#agentProgressStatus");
  const messageNode = document.querySelector("#agentProgressMessage");
  const progressBar = document.querySelector("#agentProgressBar");
  const percentNode = document.querySelector("#agentProgressPercent");
  const stepsNode = document.querySelector("#agentProgressSteps");
  const elapsedNode = document.querySelector("#agentProgressElapsed");
  const footerButton = document.querySelector(".agent-progress-footer [data-agent-progress-close]");

  title.textContent = isFailed
    ? (isCodeGeneration ? "测试代码生成未通过" : "测试规格生成失败")
    : isReviewReady
      ? (isCodeGeneration ? "测试代码已生成" : "测试规格已生成")
      : (isCodeGeneration ? "正在生成测试代码" : "正在生成测试规格");
  statusBadge.className = `status ${isFailed ? "failed" : isReviewReady ? "completed" : "running"}`;
  statusBadge.textContent = isFailed ? "失败" : isReviewReady ? "待人工审查" : statusText(status);
  messageNode.textContent = message;
  progressBar.setAttribute("aria-valuenow", String(percent));
  progressBar.querySelector("span").style.width = `${percent}%`;
  progressBar.classList.toggle("failed", isFailed);
  percentNode.textContent = isFailed ? `停止于 ${percent}%` : `${percent}%`;
  stepsNode.innerHTML = progressSteps.map((step, index) => {
    const trace = traces.get(step.trace);
    const traceStatus = String(trace?.status || "").toLowerCase();
    const stepState = ["completed", "passed", "pass", "executable"].includes(traceStatus)
      ? "completed"
      : traceStatus === "failed" || (isFailed && activeStep?.trace === step.trace)
        ? "failed"
        : traceStatus === "active" || (!trace && activeStep?.trace === step.trace)
          ? "active"
          : "pending";
    const marker = stepState === "completed" ? "✓" : stepState === "failed" ? "!" : String(index + 1);
    return `
      <li class="${stepState}">
        <span class="agent-progress-marker">${marker}</span>
        <div><strong>${escapeHtml(step.label)}</strong><small>${escapeHtml(trace?.summary || step.detail)}</small></div>
      </li>
    `;
  }).join("");
  const elapsedSeconds = agentProgressStartedAt ? Math.max(0, Math.round((Date.now() - agentProgressStartedAt) / 1000)) : 0;
  elapsedNode.textContent = `已用时 ${elapsedSeconds} 秒${agentProgressTaskId ? ` · 任务 ${agentProgressTaskId.slice(0, 8)}` : ""}`;
  footerButton.textContent = isReviewReady ? "查看并审查" : isFailed ? "关闭" : "后台运行";
}

function stopAgentProgressPolling() {
  if (agentProgressPollTimer) {
    clearTimeout(agentProgressPollTimer);
    agentProgressPollTimer = null;
  }
}

async function pollAgentProgress(taskId, requestToken) {
  if (requestToken !== agentProgressRequestToken || taskId !== agentProgressTaskId) return;
  try {
    const response = await getJson(`/api/agent/tasks/${taskId}`);
    if (requestToken !== agentProgressRequestToken) return;
    renderAgentTask(response);
    renderAgentProgress(response);
    const terminalStates = agentProgressMode === "code" ? AGENT_CODE_TERMINAL_STATES : AGENT_TESTSPEC_TERMINAL_STATES;
    if (terminalStates.has(response.task.status)) {
      stopAgentProgressPolling();
      if (agentProgressMode === "testspec") {
        // Historical TestSpec jobs share the automation task panel.
      }
      return;
    }
    agentProgressPollTimer = setTimeout(() => pollAgentProgress(taskId, requestToken), 900);
  } catch (error) {
    stopAgentProgressPolling();
    renderAgentProgress(null, `进度查询失败：${error.message}`);
    if (agentProgressMode === "testspec") {
      // Historical TestSpec jobs share the automation task panel.
    }
  }
}

function beginAgentCodeProgress(task, message) {
  stopAgentProgressPolling();
  agentProgressRequestToken += 1;
  agentProgressMode = "code";
  agentProgressTaskId = task.id;
  agentProgressStartedAt = Date.now();
  openAgentProgressModal();
  renderAgentProgress({
    task: { ...task, status: "CODE_GENERATING", summary: message },
    message,
  });
  void pollAgentProgress(task.id, agentProgressRequestToken);
}

function permissionText(permission) {
  const labels = {
    read_only: "只读",
    write_patch: "生成补丁",
    read_write_guarded: "受保护读写",
    plan_only: "仅生成计划",
  };
  return labels[permission] || "未知权限";
}

function average(values) {
  if (!values.length) {
    return "-";
  }
  const sum = values.reduce((total, value) => total + value, 0);
  return (sum / values.length).toFixed(1);
}

function shortPath(path) {
  const parts = String(path || "").split(/[\\/]/);
  return parts.slice(-2).join("\\");
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function investigationStatusText(status) {
  return {
    pending_delivery: "待投递",
    accepted: "已受理",
    investigating: "调查中",
    waiting_retest: "等待复测",
    waiting_input: "需要输入",
    completed: "已完成",
    evidence_insufficient: "证据不足",
    system_error: "系统失败",
    canceling: "取消中",
    canceled: "已取消",
  }[status] || status || "未知";
}

function renderInvestigations(items) {
  latestInvestigations = Array.isArray(items) ? items : [];
  const activeStatuses = new Set(["pending_delivery", "accepted", "investigating", "waiting_retest", "waiting_input", "canceling"]);
  if (els.investigationTotalCount) els.investigationTotalCount.textContent = latestInvestigations.length;
  if (els.investigationActiveCount) {
    els.investigationActiveCount.textContent = latestInvestigations.filter((item) => activeStatuses.has(item.status)).length;
  }
  if (els.investigationCompletedCount) {
    els.investigationCompletedCount.textContent = latestInvestigations.filter((item) => item.status === "completed").length;
  }
  if (els.investigationInconclusiveCount) {
    els.investigationInconclusiveCount.textContent = latestInvestigations.filter(
      (item) => item.status === "evidence_insufficient" || item.resolution === "inconclusive",
    ).length;
  }
  if (!els.investigationList) return;
  if (!latestInvestigations.length) {
    activeInvestigationId = "";
    els.investigationList.innerHTML = '<div class="empty-state"><strong>暂无调查</strong><span>自动触发默认处于 shadow 模式；开启后失败事件会出现在这里。</span></div>';
    renderInvestigationDetail(null);
    return;
  }
  if (!latestInvestigations.some((item) => item.investigation_id === activeInvestigationId)) {
    activeInvestigationId = latestInvestigations[0].investigation_id;
  }
  els.investigationList.innerHTML = latestInvestigations.map((item) => `
    <button class="investigation-list-item ${item.investigation_id === activeInvestigationId ? "active" : ""}" type="button" data-investigation-id="${escapeHtml(item.investigation_id)}">
      <span><strong>${escapeHtml(item.summary || "暂无摘要")}</strong><small>${escapeHtml(item.investigation_id)} · revision ${escapeHtml(item.revision)}</small></span>
      <em class="status ${statusClass(item.status)}">${escapeHtml(investigationStatusText(item.status))}</em>
    </button>
  `).join("");
  renderInvestigationDetail(latestInvestigations.find((item) => item.investigation_id === activeInvestigationId));
}

function renderInvestigationDetail(item) {
  if (!els.investigationDetail || !els.investigationDetailState) return;
  if (!item) {
    els.investigationDetailState.textContent = "请选择调查";
    els.investigationDetail.innerHTML = '<div class="empty-state"><strong>请选择一条调查</strong><span>查看证据声明、限制、建议和修复验证状态。</span></div>';
    return;
  }
  const report = item.report || {};
  const claims = Array.isArray(report.claims) ? report.claims : [];
  const recommendations = Array.isArray(report.recommended_actions) ? report.recommended_actions : [];
  const unresolved = Array.isArray(report.unresolved_questions) ? report.unresolved_questions : [];
  const verification = report.verification || {};
  els.investigationDetailState.textContent = `${investigationStatusText(item.status)} · r${item.revision}`;
  els.investigationDetail.innerHTML = `
    <section class="investigation-report-hero">
      <div><span>Resolution</span><strong>${escapeHtml(item.resolution || "未定")}</strong></div>
      <div><span>结论等级</span><strong>${escapeHtml(report.conclusion_level || "未提供")}</strong></div>
      <div><span>关联运行</span><strong>${escapeHtml((item.run_refs || []).length)}</strong></div>
    </section>
    <section class="investigation-report-section"><h3>报告摘要</h3><p>${escapeHtml(item.summary || "暂无摘要")}</p></section>
    <section class="investigation-verification">
      <div class="${verification.reproduced ? "verified" : "neutral"}"><span>是否复现</span><strong>${verification.reproduced === true ? "已复现" : verification.reproduced === false ? "未复现" : "未验证"}</strong></div>
      <div class="${verification.fix_applied ? "verified" : "neutral"}"><span>是否修复</span><strong>${verification.fix_applied ? "已应用修复" : "未应用修复"}</strong></div>
      <div class="${verification.fix_verified ? "verified" : "neutral"}"><span>修复验证</span><strong>${verification.fix_verified ? "已验证" : "未验证"}</strong></div>
    </section>
    <section class="investigation-report-section"><h3>证据关联声明</h3>${claims.length ? `<ul>${claims.map((claim) => `<li><strong>${escapeHtml(claim.text)}</strong><small>证据：${escapeHtml((claim.evidence_ids || []).join(", ") || "未关联")}</small>${(claim.limitations || []).length ? `<small>限制：${escapeHtml(claim.limitations.join("；"))}</small>` : ""}</li>`).join("")}</ul>` : '<p class="step">当前 revision 没有结构化声明。</p>'}</section>
    <section class="investigation-report-grid">
      <div><h3>建议（未执行）</h3>${recommendations.length ? `<ul>${recommendations.map((value) => `<li>${escapeHtml(value)}</li>`).join("")}</ul>` : '<p class="step">无</p>'}</div>
      <div><h3>未解问题</h3>${unresolved.length ? `<ul>${unresolved.map((value) => `<li>${escapeHtml(value)}</li>`).join("")}</ul>` : '<p class="step">无</p>'}</div>
    </section>
    <section class="investigation-report-section investigation-actions">
      <h3>人工操作</h3>
      <button class="secondary-button" type="button" data-investigation-action="input">补充输入</button>
      <button class="secondary-button" type="button" data-investigation-action="reopen">重新调查</button>
      <button class="secondary-button" type="button" data-investigation-action="cancel">停止调查</button>
      <small>停止调查不会宣称外部运行已经停止；Worker 会继续对账未完成操作。</small>
    </section>
    <footer class="investigation-report-footer"><span>Root event: ${escapeHtml(item.root_event_id)}</span><span>Report hash: ${escapeHtml(item.report_hash || "-")}</span></footer>
  `;
}

function diagnosisStatusText(status) {
  return {
    healthy: "满足目标",
    warning: "需要关注",
    critical: "性能受限",
    insufficient_data: "数据不足",
    good: "正常",
    unavailable: "未采集",
  }[status] || "未知";
}

function renderPerformanceDiagnosisCases(testCases) {
  if (!els.performanceDiagnosisCase) return;
  const previous = els.performanceDiagnosisCase.value;
  const runnable = testCases.filter(
    (testCase) => testCase.status === "ready" && testCase.supports_performance_capture !== false,
  );
  els.performanceDiagnosisCase.innerHTML = runnable.length
    ? runnable.map((testCase) => `<option value="${escapeHtml(testCase.id)}">${escapeHtml(testCase.name)} · ${escapeHtml(testCase.framework)}</option>`).join("")
    : '<option value="">没有可运行用例</option>';
  if (runnable.some((testCase) => testCase.id === previous)) {
    els.performanceDiagnosisCase.value = previous;
  } else {
    const recorded = runnable.find((testCase) => testCase.framework === "recorded_input");
    if (recorded) els.performanceDiagnosisCase.value = recorded.id;
  }
  updatePerformanceDiagnosisPlatforms();
}

function updatePerformanceDiagnosisPlatforms() {
  if (!els.performanceDiagnosisCase || !els.performanceDiagnosisPlatform) return;
  const testCase = latestTestCases.find((item) => item.id === els.performanceDiagnosisCase.value);
  const platforms = (testCase?.target_platforms || ["windows_client", "android"])
    .map((platform) => platform === "windows" ? "windows_client" : platform);
  const labels = { android: "Android", windows_client: "Windows Client", windows_server: "Windows Server" };
  const previous = els.performanceDiagnosisPlatform.value;
  els.performanceDiagnosisPlatform.innerHTML = [...new Set(platforms)]
    .filter((platform) => labels[platform])
    .map((platform) => `<option value="${escapeHtml(platform)}">${escapeHtml(labels[platform])}</option>`).join("");
  if (platforms.includes(previous)) els.performanceDiagnosisPlatform.value = previous;
  updatePerformanceDiagnosisDevice();
}

function updatePerformanceDiagnosisDevice() {
  if (!els.performanceDiagnosisDevice || !els.performanceDiagnosisPlatform) return;
  const platform = els.performanceDiagnosisPlatform.value;
  els.performanceDiagnosisDevice.value = platform === "android"
    ? (selectedDeviceId || "demo-device-001")
    : deviceIdForPlatform(platform);
}

function renderPerformanceDiagnosisDetail(diagnosis) {
  if (!els.performanceDiagnosisDetail) return;
  if (!diagnosis) {
    els.performanceDiagnosisDetail.innerHTML = '<div class="empty-state"><strong>尚未选择性能运行</strong><span>可以启动新诊断，也可以从下方历史记录打开已有结果。</span></div>';
    return;
  }
  activePerformanceDiagnosisRunId = diagnosis.run_id;
  const bottleneck = diagnosis.bottleneck || {};
  const metrics = diagnosis.metrics || {};
  const status = diagnosis.status || "insufficient_data";
  els.performanceDiagnosisQuality.textContent = `${diagnosis.data_quality || "未知数据"} · ${bottleneck.confidence || "low"} confidence`;
  const components = bottleneck.components || [];
  const componentBars = components.length ? components.map((component) => {
    return `<div class="diagnosis-component"><div><span>${escapeHtml(component.label)}</span><strong>${Number(component.value_ms).toFixed(2)} ms</strong></div><progress max="${Math.max(Number(diagnosis.frame_budget_ms) * 1.6, Number(component.value_ms), 1)}" value="${Number(component.value_ms)}"></progress></div>`;
  }).join("") : '<p class="step">没有 Game/Render/RHI/GPU 分通道数据。</p>';
  const analysisCards = (diagnosis.analyses || []).map((item) => `
    <article class="diagnosis-analysis ${escapeHtml(item.status)}">
      <span class="diagnosis-analysis-state">${escapeHtml(diagnosisStatusText(item.status))}</span>
      <strong>${escapeHtml(item.title)}</strong>
      <p>${escapeHtml(item.summary)}</p>
    </article>
  `).join("");
  const tracePaths = diagnosis.artifacts?.trace_paths || [];
  els.performanceDiagnosisDetail.innerHTML = `
    <section class="diagnosis-hero ${escapeHtml(status)}">
      <div><span>${escapeHtml(diagnosisStatusText(status))}</span><h3>${escapeHtml(diagnosis.headline)}</h3><p>${escapeHtml(bottleneck.reason || "")}</p></div>
      <div class="diagnosis-score"><strong>${Number(metrics.avg_fps || 0).toFixed(1)}</strong><span>平均 FPS</span><small>目标 ${Number(diagnosis.target_fps).toFixed(0)} FPS</small></div>
    </section>
    <section class="diagnosis-kpis">
      <div><span>1% Low</span><strong>${metrics.one_percent_low_fps == null ? "—" : Number(metrics.one_percent_low_fps).toFixed(1)}</strong></div>
      <div><span>Frame P95</span><strong>${metrics.p95_frame_time_ms == null ? "—" : `${Number(metrics.p95_frame_time_ms).toFixed(2)} ms`}</strong></div>
      <div><span>长帧 >50ms</span><strong>${Number(metrics.hitch_over_50ms_count || metrics.hitch_count || 0)}</strong></div>
      <div><span>内存变化</span><strong>${metrics.memory_delta_mb == null ? "—" : `${Number(metrics.memory_delta_mb) >= 0 ? "+" : ""}${Number(metrics.memory_delta_mb).toFixed(1)} MB`}</strong></div>
    </section>
    <section class="diagnosis-block"><div class="subsection-head"><strong>瓶颈通道</strong><span>竖线代表目标帧预算</span></div>${componentBars}</section>
    <section class="diagnosis-analysis-grid">${analysisCards}</section>
    <section class="diagnosis-advice"><div><strong>建议下一步</strong>${(diagnosis.recommendations || []).map((item) => `<p>• ${escapeHtml(item)}</p>`).join("") || '<p>• 当前没有额外建议。</p>'}</div><div><strong>结论边界</strong>${(diagnosis.limitations || []).map((item) => `<p>• ${escapeHtml(item)}</p>`).join("")}</div></section>
    ${tracePaths.length ? `<div class="button-row diagnosis-actions">${renderTraceActions(tracePaths)}</div>` : ""}
  `;
}

function renderPerformanceDiagnoses(diagnoses) {
  if (!els.performanceDiagnosisList) return;
  latestPerformanceDiagnoses = diagnoses || [];
  els.performanceDiagnosisCount.textContent = String(latestPerformanceDiagnoses.length);
  if (!latestPerformanceDiagnoses.length) {
    els.performanceDiagnosisList.innerHTML = '<div class="empty-state"><strong>还没有可分析的性能运行</strong><span>选择一个测试场景开始第一次诊断。</span></div>';
    renderPerformanceDiagnosisDetail(null);
    return;
  }
  if (!latestPerformanceDiagnoses.some((item) => item.run_id === activePerformanceDiagnosisRunId)) {
    activePerformanceDiagnosisRunId = latestPerformanceDiagnoses[0].run_id;
  }
  els.performanceDiagnosisList.innerHTML = latestPerformanceDiagnoses.map((diagnosis) => `
    <button type="button" class="diagnosis-history-item ${diagnosis.run_id === activePerformanceDiagnosisRunId ? "active" : ""}" data-diagnosis-run="${escapeHtml(diagnosis.run_id)}">
      <div><strong>${escapeHtml(diagnosis.case_name || diagnosis.run_id)}</strong><span>${escapeHtml(diagnosis.target_platform)} · ${escapeHtml(diagnosis.device_id)}</span></div>
      <div><b>${escapeHtml(diagnosis.bottleneck?.label || "数据不足")}</b><span class="status ${statusClass(diagnosis.status)}">${escapeHtml(diagnosisStatusText(diagnosis.status))}</span></div>
    </button>
  `).join("");
  renderPerformanceDiagnosisDetail(latestPerformanceDiagnoses.find((item) => item.run_id === activePerformanceDiagnosisRunId));
}

function renderPerformanceFaultRuns(runs) {
  if (!els.performanceFaultRunList) return;
  latestPerformanceFaultRuns = runs;
  const typeLabels = {
    game_thread_cpu: "Game Thread CPU",
    render_thread_cpu: "Render Thread CPU",
    gpu: "GPU 压力",
    memory_retention: "内存驻留",
    memory_churn: "内存抖动",
    memory_bandwidth: "内存读写带宽",
    synchronous_asset_load: "同步加载 Hitch",
    unknown_frame_degradation: "未归因帧退化",
  };
  const roleLabels = {
    calibration_control: "校准对照",
    false_positive_validation: "误报验证",
    fault_detection_evaluation: "故障检测",
  };
  const statusLabels = {
    queued: "排队中",
    running: "执行中",
    completed: "已完成",
    failed: "失败",
    cancelled: "已取消",
    valid: "环境有效",
    invalid_environment: "环境无效",
    inconclusive: "数据不足",
    pending: "待评测",
  };
  const metricValue = (value, digits = 3) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
  updatePerformanceFaultReferenceOptions();
  if (!runs.length) {
    els.performanceFaultRunList.innerHTML = '<div class="fault-run-empty"><span>还没有评测记录<br /><small>从左侧创建第一次环境校准</small></span></div>';
    return;
  }
  els.performanceFaultRunList.innerHTML = runs.map((run) => {
    const evaluation = run.evaluation || {};
    const validity = evaluation.diagnosis_validity || evaluation.experiment_validity || (run.status === "completed" ? "inconclusive" : "pending");
    const environment = evaluation.environment || {};
    const validityReasons = [...(evaluation.validity_reasons || []), ...(evaluation.diagnosis_reasons || [])].join("；");
    const isControl = Boolean(run.plan?.control);
    const faultNames = (run.plan?.faults || []).map((item) => typeLabels[item.type] || item.type);
    const title = isControl ? (roleLabels[evaluation.evaluation_role] || "无故障对照") : (faultNames.join(" + ") || "故障实验");
    const createdAt = String(run.created_at || "").replace("T", " ").slice(0, 19);
    const runClass = run.status === "failed" ? "is-failed"
      : ["running", "queued", "recovering"].includes(run.status) ? "is-running"
        : validity === "valid" ? "is-valid" : "is-invalid";
    const metrics = validity !== "valid" ? [["PRECISION", "—", false], ["RECALL", "—", false], ["F1", "—", false], ["IOU", "—", false]] : isControl
      ? [
          ["误报", evaluation.false_positives, validity === "valid" && Number(evaluation.false_positives || 0) === 0],
          ["FP / HOUR", metricValue(evaluation.false_positives_per_hour, 1), validity === "valid" && Number(evaluation.false_positives_per_hour || 0) === 0],
          ["检测区间", (run.detection || []).length, validity === "valid" && !(run.detection || []).length],
          ["帧样本", environment.baseline_quality?.sample_count ?? "—", false],
        ]
      : [
          ["PRECISION", metricValue(evaluation.precision), Number(evaluation.precision) >= 0.8],
          ["RECALL", metricValue(evaluation.recall), Number(evaluation.recall) >= 0.8],
          ["F1", metricValue(evaluation.f1), Number(evaluation.f1) >= 0.8],
          ["IOU", metricValue(evaluation.mean_iou), Number(evaluation.mean_iou) >= 0.7],
        ];
    const message = run.error || validityReasons || (
      run.status === "completed" && validity === "valid"
        ? (isControl ? "动作回放与环境校验通过，可用于误报统计或作为故障实验基准。" : `检测到 ${(run.detection || []).length} 个异常区间。`)
        : "正在等待设备资源、环境校验或评测结果。"
    );
    const detections = (run.detection || []).map((item) => `
      <li>
        <div class="fault-detection-head"><strong>${escapeHtml(typeLabels[item.type] || item.type)}</strong><span class="fault-detection-score">score ${Number(item.score ?? item.confidence ?? 0).toFixed(2)}</span></div>
        <small>${escapeHtml(item.severity || "regression_only")} · ${escapeHtml((item.secondary_signals || []).join(", ") || "无伴生信号")}${item.confidence_calibrated ? "" : " · 未做概率校准"}</small>
        <pre class="fault-evidence">${escapeHtml(JSON.stringify(item.evidence || {}, null, 2))}</pre>
      </li>
    `).join("");
    return `<article class="fault-run-card ${runClass}">
      <div class="fault-run-main">
        <div class="fault-run-title-row">
          <div><h3>${escapeHtml(title)}</h3><p>${escapeHtml(run.id.slice(0, 8))} · ${escapeHtml(createdAt || "时间未知")}</p></div>
          <div class="fault-status-group"><span class="status ${statusClass(run.status)}">${escapeHtml(statusLabels[run.status] || run.status)}</span>${run.status === "completed" ? `<span class="status ${statusClass(validity)}">${escapeHtml(statusLabels[validity] || validity)}</span>` : ""}</div>
        </div>
        <div class="fault-run-context"><span>${escapeHtml(run.target_platform)}</span><span>${escapeHtml(run.device_id)}</span><span>${escapeHtml(run.plan?.scenario_id || "default")}</span><span>${escapeHtml(run.plan?.dataset_split || "development")}</span></div>
        <div class="fault-score-grid">${metrics.map(([label, value, good]) => `<div><span>${escapeHtml(label)}</span><strong class="${good ? "good" : ""}">${escapeHtml(value)}</strong></div>`).join("")}</div>
        <p class="fault-run-message">${escapeHtml(message)}</p>
      </div>
      <details class="fault-run-details"><summary>查看环境与检测证据</summary>
        <div class="fault-run-detail-body">
          ${(evaluation.fault_reports || []).map(renderFaultExecutionReport).join("")}
          ${evaluation.fault_reports?.length ? "" : (evaluation.injection_evidence || []).map((item) => `<div><b>${escapeHtml(item.fault_id)}</b><p>${escapeHtml(formatFaultWorkloadRequest(item.requested))}</p>${formatFaultWorkloadEvidence(item.actual)}</div>`).join("")}
          <div class="fault-meta-grid">
            <div><span>评测角色</span><strong>${escapeHtml(roleLabels[evaluation.evaluation_role] || "待确定")}</strong></div>
            <div><span>画质 / 帧预算</span><strong>${escapeHtml(run.plan?.quality_profile || "default")} / ${Number(run.plan?.expected_frame_budget_ms || 16.667).toFixed(3)} ms</strong></div>
            <div><span>地图 / 阶段</span><strong>${escapeHtml(environment.map_name || "未知")} / ${escapeHtml(environment.game_phase || "未知")}</strong></div>
            <div><span>分辨率 / FPS</span><strong>${escapeHtml(environment.screen_width || "?")}×${escapeHtml(environment.screen_height || "?")} / ${escapeHtml(environment.fps_limit ?? "?")}</strong></div>
            <div><span>基准 Control</span><strong>${escapeHtml(run.plan?.reference_control_run_id ? run.plan.reference_control_run_id.slice(0, 12) : "未绑定")}</strong></div>
            <div><span>环境指纹</span><strong>${escapeHtml((environment.fingerprint || "未生成").slice(0, 16))}</strong></div>
          </div>
          ${detections ? `<ul class="fault-detection-list">${detections}</ul>` : (validity === "valid" ? '<div class="fault-healthy-state"><b>✓</b><span>没有输出异常区间，本次运行在当前检测规则下保持健康。</span></div>' : "")}
        </div>
      </details>
    </article>`;
  }).join("");
}

function platformMatches(platform, selectedPlatform) {
  if (selectedPlatform === "all") return true;
  if (selectedPlatform === "windows_client") return platform === "windows" || platform === "windows_client";
  return platform === selectedPlatform;
}

function canonicalExecutionPlatform(platform) {
  return platform === "windows" ? "windows_client" : platform;
}

function caseSupportsPlatform(testCase, selectedPlatform) {
  return (testCase.target_platforms || []).some((platform) => platformMatches(platform, selectedPlatform));
}

function caseMatchesFilters(testCase) {
  if (activeCaseCategory !== "all" && testCase.category_id !== activeCaseCategory) {
    return false;
  }
  if (activeCasePlatform !== "all" && !caseSupportsPlatform(testCase, activeCasePlatform)) {
    return false;
  }
  if (activeCaseStatus !== "all" && testCase.status !== activeCaseStatus) {
    return false;
  }
  if (activeCaseQuery) {
    const haystack = [
      testCase.name,
      testCase.description,
      testCase.framework,
      testCase.suite,
      testCase.category?.name,
      ...(testCase.tags || []),
      ...(testCase.target_platforms || []),
      ...(testCase.target_platforms || []).map(platformLabel),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(activeCaseQuery);
  }
  return true;
}

function isMinimalWorldCase(testCase) {
  return testCase?.execution_mode === "minimal_world" || testCase?.supports_performance_capture === false;
}

function runsForCase(caseId) {
  return latestCaseRuns.filter((run) => run.case_id === caseId);
}

function caseRunStats(caseId, runs = runsForCase(caseId)) {
  const completed = runs.filter((run) => ["passed", "failed", "skipped"].includes(run.status));
  const passed = completed.filter((run) => run.status === "passed").length;
  const failed = completed.filter((run) => run.status === "failed").length;
  const skipped = completed.filter((run) => run.status === "skipped").length;
  const passRate = completed.length ? Math.round((passed / completed.length) * 100) : null;
  return {
    total: completed.length,
    passed,
    failed,
    skipped,
    passRate,
    latest: runs[0] || null,
  };
}

function renderCaseStatsLine(testCase, runs) {
  const stats = caseRunStats(testCase.id, runs);
  const latestStatus = stats.latest ? statusText(stats.latest.status) : "暂无";
  const latestMeta = stats.latest
    ? `${platformLabel(stats.latest.target_platform)} / ${stats.latest.started_at || "未记录时间"}`
    : "还没有执行记录";
  const passRate = stats.passRate === null ? "暂无" : `${stats.passRate}%`;
  const passMeta = stats.total ? `${stats.passed} 通过 / ${stats.failed} 失败 / ${stats.skipped} 跳过` : "暂无统计样本";
  return `
    <div class="case-stats-grid">
      <div class="case-stat-cell">
        <span>最近执行</span>
        <strong>${escapeHtml(latestStatus)}</strong>
        <small>${escapeHtml(latestMeta)}</small>
      </div>
      <div class="case-stat-cell">
        <span>通过率</span>
        <strong>${escapeHtml(passRate)}</strong>
        <small>${escapeHtml(passMeta)}</small>
      </div>
    </div>
  `;
}

function renderTraceActions(traceFiles) {
  if (!traceFiles || !traceFiles.length) {
    return "";
  }
  return `
    <div class="trace-list">
      ${traceFiles
        .map(
          (tracePath) => `
        <div class="trace-row">
          <span class="trace-path" title="${escapeHtml(tracePath)}">${escapeHtml(shortPath(tracePath))}</span>
          <button class="trace-button" type="button" data-open-trace="${escapeHtml(tracePath)}">打开 Insights</button>
        </div>
      `,
        )
        .join("")}
    </div>
  `;
}

function renderArtifactActions(csvFiles, reportFiles) {
  const artifacts = [
    ...(csvFiles || []).map((path) => ({ path, label: "打开 CSV" })),
    ...(reportFiles || []).map((path) => ({ path, label: "打开报告" })),
  ];
  if (!artifacts.length) {
    return "";
  }
  return `
    <div class="trace-list">
      ${artifacts
        .map(
          (artifact) => `
        <div class="trace-row">
          <span class="trace-path" title="${escapeHtml(artifact.path)}">${escapeHtml(shortPath(artifact.path))}</span>
          <button class="trace-button" type="button" data-open-artifact="${escapeHtml(artifact.path)}">${escapeHtml(artifact.label)}</button>
        </div>
      `,
        )
        .join("")}
    </div>
  `;
}

function metricText(label, value, unit = "", zeroMeansMissing = true) {
  const number = Number(value || 0);
  if (!Number.isFinite(number) || (zeroMeansMissing && number <= 0)) {
    return `${label} 未采集`;
  }
  return `${label} ${number}${unit}`;
}

function normalizedPerformanceSummary(perf) {
  const standard = perf?.standard_summary || {};
  const metrics = standard.metrics || perf?.metrics || {};
  const server = standard.server || perf?.server || {};
  const artifacts = standard.artifacts || perf?.artifacts || {};
  return {
    metrics: {
      avg_fps: metrics.avg_fps ?? perf?.avg_fps ?? 0,
      avg_frame_time_ms: metrics.avg_frame_time_ms ?? perf?.avg_frame_time_ms ?? 0,
      p95_frame_time_ms: metrics.p95_frame_time_ms ?? perf?.p95_frame_time_ms ?? 0,
      p99_frame_time_ms: metrics.p99_frame_time_ms ?? perf?.p99_frame_time_ms ?? null,
      one_percent_low_fps: metrics.one_percent_low_fps ?? perf?.one_percent_low_fps ?? null,
      game_thread_ms: metrics.game_thread_ms ?? perf?.avg_game_thread_time_ms ?? 0,
      render_thread_ms: metrics.render_thread_ms ?? perf?.avg_render_thread_time_ms ?? 0,
      gpu_ms: metrics.gpu_ms ?? perf?.avg_gpu_time_ms ?? 0,
      hitch_count: metrics.hitch_count ?? perf?.hitch_count ?? 0,
      cpu_percent: metrics.cpu_percent ?? perf?.avg_cpu_percent ?? 0,
      memory_mb: metrics.memory_mb ?? perf?.avg_memory_mb ?? 0,
      memory_peak_mb: metrics.memory_peak_mb ?? perf?.memory_peak_mb ?? null,
      temperature_c: metrics.temperature_c ?? perf?.avg_temperature_c ?? 0,
      sample_count: metrics.sample_count ?? perf?.sample_count ?? 0,
    },
    server: {
      tick_ms: server.tick_ms ?? perf?.avg_server_tick_ms ?? 0,
      cpu_percent: server.cpu_percent ?? 0,
      memory_mb: server.memory_mb ?? 0,
    },
    artifacts: {
      csv_paths: artifacts.csv_paths || perf?.csv_files || [],
      perf_report_paths: artifacts.perf_report_paths || perf?.perf_report_files || [],
      trace_paths: artifacts.trace_paths || perf?.trace_files || [],
      raw_log_path: artifacts.raw_log_path || "",
      gauntlet_report_path: artifacts.gauntlet_report_path || "",
      upload_dir: artifacts.upload_dir || "",
    },
  };
}

const PERFORMANCE_CHART_COLORS = ["#2563eb", "#ef5da8", "#16a085", "#7c3aed"];

function makeSvg(tag, attributes = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, String(value)));
  return node;
}

function mountPerformanceTrendChart(container, chart) {
  const metricNumber = (value) => value === null || value === undefined || value === "" ? Number.NaN : Number(value);
  const series = Array.isArray(chart?.series)
    ? chart.series.filter((item) => Array.isArray(item.values) && item.values.some((value) => metricNumber(value) > 0))
    : [];
  const frames = Array.isArray(chart?.frames) ? chart.frames.map(Number) : [];
  if (!series.length || !frames.length) return;

  const width = 960;
  const height = 310;
  const plot = { left: 54, top: 34, right: 24, bottom: 48 };
  const plotWidth = width - plot.left - plot.right;
  const plotHeight = height - plot.top - plot.bottom;
  const values = series.flatMap((item) => item.values).map(metricNumber).filter((value) => Number.isFinite(value) && value >= 0);
  const rawMax = Math.max(...values, 1);
  const magnitude = 10 ** Math.floor(Math.log10(rawMax));
  const yMax = Math.ceil(rawMax / magnitude) * magnitude;
  const firstFrame = Number(frames[0] || 0);
  const lastFrame = Number(frames.at(-1) ?? firstFrame + 1);
  const frameRange = Math.max(1, lastFrame - firstFrame);
  const xAt = (index) => plot.left + ((Number(frames[index]) - firstFrame) / frameRange) * plotWidth;
  const yAt = (value) => plot.top + plotHeight - (Number(value) / yMax) * plotHeight;
  container.replaceChildren();
  const header = document.createElement("div");
  header.className = "performance-trend-head";
  const title = document.createElement("div");
  title.innerHTML = `<strong>${escapeHtml(chart.title || "逐帧性能指标趋势")}</strong><span>${Number(chart.original_sample_count || frames.length)} 帧 · 单位 ${escapeHtml(chart.unit || "ms")}</span>`;
  const legend = document.createElement("div");
  legend.className = "performance-trend-legend";
  series.forEach((item, index) => {
    const legendItem = document.createElement("span");
    const correlation = metricNumber(item.correlation_to_target ?? item.correlation_to_gpu);
    const correlationText = item.id !== chart.target_series_id && Number.isFinite(correlation)
      ? ` · 相关 ${correlation >= 0 ? "+" : ""}${correlation.toFixed(2)}`
      : "";
    legendItem.innerHTML = `<i style="--series-color:${PERFORMANCE_CHART_COLORS[index % PERFORMANCE_CHART_COLORS.length]}"></i>${escapeHtml(item.label)}${correlationText}`;
    legend.appendChild(legendItem);
  });
  header.append(title, legend);

  const stage = document.createElement("div");
  stage.className = "performance-trend-stage";
  const svg = makeSvg("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": chart.title || "逐帧性能指标趋势",
  });
  for (let tick = 0; tick <= 4; tick += 1) {
    const value = (yMax * tick) / 4;
    const y = yAt(value);
    svg.appendChild(makeSvg("line", { x1: plot.left, y1: y, x2: width - plot.right, y2: y, class: "performance-grid-line" }));
    const label = makeSvg("text", { x: plot.left - 10, y: y + 4, class: "performance-axis-label", "text-anchor": "end" });
    label.textContent = Number.isInteger(value) ? String(value) : value.toFixed(1);
    svg.appendChild(label);
  }
  for (let tick = 0; tick <= 5; tick += 1) {
    const frame = Math.round(firstFrame + (frameRange * tick) / 5);
    const x = plot.left + (plotWidth * tick) / 5;
    const label = makeSvg("text", { x, y: height - 19, class: "performance-axis-label", "text-anchor": "middle" });
    label.textContent = String(frame);
    svg.appendChild(label);
  }
  series.forEach((item, seriesIndex) => {
    let pathData = "";
    let open = false;
    item.values.forEach((value, index) => {
      const numeric = metricNumber(value);
      if (!Number.isFinite(numeric) || numeric < 0) {
        open = false;
        return;
      }
      pathData += `${open ? "L" : "M"}${xAt(index).toFixed(2)},${yAt(numeric).toFixed(2)} `;
      open = true;
    });
    svg.appendChild(makeSvg("path", {
      d: pathData.trim(),
      class: "performance-series-line",
      stroke: PERFORMANCE_CHART_COLORS[seriesIndex % PERFORMANCE_CHART_COLORS.length],
    }));
  });
  const crosshair = makeSvg("line", { y1: plot.top, y2: plot.top + plotHeight, class: "performance-crosshair" });
  crosshair.hidden = true;
  svg.appendChild(crosshair);
  const overlay = makeSvg("rect", {
    x: plot.left,
    y: plot.top,
    width: plotWidth,
    height: plotHeight,
    class: "performance-chart-overlay",
    tabindex: "0",
  });
  svg.appendChild(overlay);
  const tooltip = document.createElement("div");
  tooltip.className = "performance-chart-tooltip";
  tooltip.hidden = true;
  let activeIndex = 0;
  const showPoint = (index) => {
    activeIndex = Math.max(0, Math.min(frames.length - 1, index));
    const x = xAt(activeIndex);
    crosshair.setAttribute("x1", x);
    crosshair.setAttribute("x2", x);
    crosshair.hidden = false;
    tooltip.replaceChildren();
    const frameLabel = document.createElement("strong");
    frameLabel.textContent = `帧 ${frames[activeIndex]}`;
    tooltip.appendChild(frameLabel);
    series.forEach((item, seriesIndex) => {
      const value = metricNumber(item.values[activeIndex]);
      const row = document.createElement("span");
      row.style.setProperty("--series-color", PERFORMANCE_CHART_COLORS[seriesIndex % PERFORMANCE_CHART_COLORS.length]);
      row.textContent = `${item.label}  ${Number.isFinite(value) ? `${value.toFixed(2)} ${chart.unit || "ms"}` : "未采集"}`;
      tooltip.appendChild(row);
    });
    tooltip.hidden = false;
    const leftPercent = ((x - plot.left) / plotWidth) * 100;
    tooltip.style.left = `${Math.max(8, Math.min(92, leftPercent))}%`;
  };
  const hidePoint = () => {
    crosshair.hidden = true;
    tooltip.hidden = true;
  };
  overlay.addEventListener("pointermove", (event) => {
    const rect = svg.getBoundingClientRect();
    const localX = ((event.clientX - rect.left) / rect.width) * width;
    const ratio = Math.max(0, Math.min(1, (localX - plot.left) / plotWidth));
    const targetFrame = firstFrame + ratio * frameRange;
    let nearest = 0;
    for (let index = 1; index < frames.length; index += 1) {
      if (Math.abs(frames[index] - targetFrame) < Math.abs(frames[nearest] - targetFrame)) nearest = index;
    }
    showPoint(nearest);
  });
  overlay.addEventListener("pointerleave", hidePoint);
  overlay.addEventListener("focus", () => showPoint(activeIndex));
  overlay.addEventListener("blur", hidePoint);
  overlay.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    showPoint(activeIndex + (event.key === "ArrowRight" ? 1 : -1));
  });
  stage.append(svg, tooltip);
  container.append(header, stage);
}

function renderDiagnosis(diagnosis) {
  const signals = diagnosis?.signals || [];
  if (!signals.length) {
    return '<p class="step">未发现明确失败模式。</p>';
  }
  return `
    <div class="step">分类：${escapeHtml(diagnosis.primary_category || "unknown")} / 置信度：${escapeHtml(
      Math.round(Number(diagnosis.confidence || 0) * 100),
    )}% / 建议归属：${escapeHtml(diagnosis.suggested_owner || "unassigned")}</div>
    ${diagnosis.fingerprint ? `<div class="step">故障指纹：${escapeHtml(diagnosis.fingerprint)}</div>` : ""}
    ${diagnosis.last_successful_step ? `<div class="step">最后成功步骤：${escapeHtml(diagnosis.last_successful_step)}</div>` : ""}
    <div class="diagnosis-list">
      ${signals
        .map(
          (signal) => `
        <article class="diagnosis-item severity-${escapeHtml(signal.severity || "low")}">
          <div class="panel-head compact">
            <strong>${escapeHtml(signal.title || signal.category)}</strong>
            <span class="soft-label">${escapeHtml(signal.severity || "info")}</span>
          </div>
          ${signal.evidence ? `<pre class="log-tail">${escapeHtml(signal.evidence)}</pre>` : ""}
          <p class="step">${escapeHtml(signal.suggestion || "")}</p>
        </article>
      `,
        )
        .join("")}
    </div>
  `;
}

function renderReportArtifactList(items, emptyText) {
  if (!items || !items.length) {
    return `<p class="step">${emptyText}</p>`;
  }
  return `
    <div class="trace-list">
      ${items
        .map(
          (item) => `
        <div class="trace-row">
          <span class="trace-path" title="${escapeHtml(item.path)}">${escapeHtml(item.label || shortPath(item.path))}</span>
          ${
            item.action === "trace"
              ? `<button class="trace-button" type="button" data-open-trace="${escapeHtml(item.path)}">打开 Insights</button>`
              : item.action === "artifact"
              ? `<button class="trace-button" type="button" data-open-artifact="${escapeHtml(item.path)}">打开</button>`
              : ""
          }
        </div>
      `,
        )
        .join("")}
    </div>
  `;
}

function renderLogTails(logcat) {
  const tails = logcat?.tail || [];
  if (!tails.length && !logcat?.excerpt) {
    return '<p class="step">暂无日志摘要。</p>';
  }
  const excerpt = logcat?.excerpt ? `<pre class="log-tail">${escapeHtml(logcat.excerpt)}</pre>` : "";
  const rawTails = tails
    .map(
      (tail) => `
      <details class="log-tail-block">
        <summary>${escapeHtml(shortPath(tail.path))}${tail.exists ? "" : "（文件不存在）"}</summary>
        <pre class="log-tail">${escapeHtml((tail.lines || []).join("\n"))}</pre>
      </details>
    `,
    )
    .join("");
  return `${excerpt}${rawTails}`;
}

function renderRunReport(report) {
  const run = report.run || {};
  const charts = performanceChartsForRun(run);
  const chartSlots = [
    { target: "frame_time", title: "FrameTime 趋势与关键指标叠加图" },
    { target: "gpu_time", title: "GPUTime 趋势与关键指标叠加图" },
  ].map((slot) => ({ ...slot, chartIndex: charts.findIndex((chart) => chart?.target_series_id === slot.target) }));
  const diagnosis = report.diagnosis || {};
  const csvItems = [
    ...((report.performance_csv?.paths || []).map((path) => ({ path, action: "artifact" }))),
    ...((report.performance_csv?.perf_report_paths || []).map((path) => ({ path, action: "artifact" }))),
  ];
  const traceItems = (report.unreal_insights?.trace_paths || []).map((path) => ({ path, action: "trace" }));
  const gauntletItems = [report.gauntlet?.report_path]
    .filter(Boolean)
    .map((path) => ({ path, action: "artifact", label: `Gauntlet：${shortPath(path)}` }));
  const junitHref = `${API_ORIGIN}${report.junit?.download_url || `/api/test-case-runs/${encodeURIComponent(run.id)}/junit.xml`}`;
  const metrics = report.performance_csv?.metrics || {};
  const insightsMetrics = report.unreal_insights?.metrics || {};
  const visualSummary = report.visual?.summary || {};
  const visualResults = report.visual?.results || [];
  return `
    <section class="detail-section">
      <div class="detail-section-head">
        <div>
          <p class="section-kicker">Run Report</p>
          <h3>${escapeHtml(run.case_name || run.id)}</h3>
        </div>
        <span class="status ${statusClass(run.status)}">${statusText(run.status)}</span>
      </div>
      <div class="meta-line">${escapeHtml(run.target_platform)} / ${escapeHtml(displayDeviceId(run))} / ${escapeHtml(run.started_at)}</div>
      <div class="case-metric-grid">
        <div><span>FPS</span><strong>${escapeHtml(displayMetricValue(metrics.avg_fps))}</strong></div>
        <div><span>P95 帧耗时</span><strong>${escapeHtml(displayMetricValue(metrics.p95_frame_time_ms, "ms"))}</strong></div>
        <div><span>GT</span><strong>${escapeHtml(displayMetricValue(metrics.game_thread_ms || insightsMetrics.game_thread_ms, "ms"))}</strong></div>
        <div><span>GPU</span><strong>${escapeHtml(displayMetricValue(metrics.gpu_ms || insightsMetrics.gpu_ms, "ms"))}</strong></div>
      </div>
      <p class="step">${escapeHtml(run.result_summary || "")}</p>
    </section>
    <section class="detail-section execution-chart-section">
      <div class="detail-section-head"><strong>逐帧性能图</strong><span class="soft-label">动作窗口</span></div>
      ${chartSlots.map((slot) => slot.chartIndex >= 0
        ? `<div class="performance-trend" data-run-report-chart-index="${slot.chartIndex}"></div>`
        : `<div class="empty-state compact chart-empty-state"><strong>${escapeHtml(slot.title)}</strong><span>对应指标未采集，无法绘图；缺失值不会用 0 补齐。</span></div>`).join("")}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>失败诊断</strong><span class="soft-label">${escapeHtml(diagnosis.summary || "")}</span></div>
      ${renderDiagnosis(diagnosis)}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>视觉质量</strong><span class="soft-label">${visualResults.length} 个检查点 / ${Number(visualSummary.pending || 0)} 个待分析</span></div>
      <div class="case-metric-grid">
        <div><span>通过</span><strong>${Number(visualSummary.pass || 0)}</strong></div>
        <div><span>失败</span><strong>${Number(visualSummary.fail || 0)}</strong></div>
        <div><span>待复核</span><strong>${Number(visualSummary.review || 0)}</strong></div>
        <div><span>不可用</span><strong>${Number(visualSummary.unavailable || 0)}</strong></div>
      </div>
      ${visualResults.length ? `<div class="visual-result-list">${visualResults.map((item) => `
        <article class="visual-result-card status-${escapeHtml(item.visual_status || "unavailable")}">
          <div class="detail-section-head"><strong>${escapeHtml(item.checkpoint_id || "checkpoint")}</strong><span class="status ${statusClass(item.visual_status)}">${escapeHtml(item.visual_status || "unavailable")}</span></div>
          <p class="step">${escapeHtml(item.reason_code || "")} · score=${item.score == null ? "N/A" : escapeHtml(Number(item.score).toFixed(4))}</p>
          ${renderReportArtifactList(Object.entries(item.artifacts || {}).map(([label, path]) => ({ path, action: "artifact", label })), "暂无视觉产物。")}
        </article>`).join("")}</div>` : '<p class="step">当前运行没有声明视觉检查点。</p>'}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>JUnit</strong><a class="secondary-button" href="${escapeHtml(junitHref)}" target="_blank" rel="noreferrer">下载 XML</a></div>
      <pre class="log-tail">${escapeHtml(report.junit?.xml || "")}</pre>
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>Logcat / 原始日志</strong><span class="soft-label">${(report.logcat?.raw_log_paths || []).length} 个文件</span></div>
      ${renderLogTails(report.logcat)}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>性能 CSV / PerfReport</strong><span class="soft-label">${csvItems.length} 个产物</span></div>
      ${renderReportArtifactList(csvItems, "暂无 CSV 或 PerfReport 产物。")}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>Unreal Insights</strong><span class="soft-label">${traceItems.length} 条 Trace</span></div>
      ${report.unreal_insights?.trace_export_dir ? `<p class="step">导出目录：${escapeHtml(report.unreal_insights.trace_export_dir)}</p>` : ""}
      ${renderReportArtifactList(traceItems, "暂无 Unreal Insights Trace。")}
    </section>
    <section class="detail-section">
      <div class="detail-section-head"><strong>Gauntlet</strong><span class="soft-label">${escapeHtml(report.gauntlet?.upload_dir || "无上传目录")}</span></div>
      ${renderReportArtifactList(gauntletItems, "暂无 Gauntlet 报告。")}
    </section>
  `;
}

function deviceIdForPlatform(platform) {
  if (platform === "windows_server") {
    return LOCAL_WINDOWS_SERVER_ID;
  }
  if (platform === "windows" || platform === "windows_client") {
    return LOCAL_WINDOWS_CLIENT_ID;
  }
  return String(selectedDeviceId || els.deviceIdInput.value || "").trim();
}

function displayDeviceId(run) {
  if (run.target_platform === "windows_server" || run.target_id === "windows_server") {
    return "Windows Server 本机";
  }
  if (["windows", "windows_client"].includes(run.target_platform) || run.target_id === "windows_client") {
    return "Windows Client 本机";
  }
  return run.device_id;
}

function platformLabel(platform) {
  const labels = {
    android: "Android",
    windows: "Windows Client",
    windows_client: "Windows Client",
    windows_server: "Windows Server 联机",
  };
  return labels[platform] || "未知平台";
}

function renderCaseActions(testCase) {
  const minimalWorld = isMinimalWorldCase(testCase);
  const platforms = testCase.target_platforms || [];
  const runButtons = platforms
    .map(
      (platform) => `
        <button class="secondary-button" type="button" data-run-case="${escapeHtml(testCase.id)}" data-platform="${escapeHtml(platform)}" ${
          testCase.status !== "ready" ? "disabled" : ""
        } data-minimal-world="${minimalWorld ? "true" : "false"}">${escapeHtml(
          minimalWorld ? "本机 Editor" : platformLabel(platform),
        )}</button>
      `,
    )
    .join("");

  return `
    <div class="case-actions">
      <button class="secondary-button" type="button" data-open-case="${escapeHtml(testCase.id)}">详情 / 编辑</button>
      <button class="secondary-button" type="button" data-add-case-batch="${escapeHtml(testCase.id)}" ${
        testCase.status !== "ready" || selectedBatchCases.some((item) => item.case_id === testCase.id) ? "disabled" : ""
      }>${selectedBatchCases.some((item) => item.case_id === testCase.id) ? "已加入跑测" : "加入跑测"}</button>
      ${runButtons || '<button class="secondary-button" type="button" disabled>无可运行设备</button>'}
    </div>
  `;
}

function canonicalCasePlatforms(testCase) {
  return [...new Set((testCase.target_platforms || []).map(canonicalExecutionPlatform))];
}

function batchCaseSupportsPlatform(testCase, platform) {
  if (platform === "windows") {
    return canonicalCasePlatforms(testCase).some((value) => value.startsWith("windows"));
  }
  return canonicalCasePlatforms(testCase).includes(canonicalExecutionPlatform(platform));
}

function addCaseToBatch(caseId) {
  if (selectedBatchCases.some((item) => item.case_id === caseId)) return;
  const testCase = latestTestCases.find((item) => item.id === caseId);
  if (!testCase || testCase.status !== "ready") return;
  if (!selectedBatchCases.length) {
    const platforms = canonicalCasePlatforms(testCase);
    const preferredPlatform = platforms.some((value) => value.startsWith("windows")) ? "windows" : platforms[0];
    if (preferredPlatform && !batchCaseSupportsPlatform(testCase, els.runBatchPlatform.value)) {
      els.runBatchPlatform.value = preferredPlatform;
      updateRunBatchDevice();
    }
  }
  selectedBatchCases.push({ case_id: caseId, repeat_count: "", timeout_seconds: "", retry_count: "" });
  renderRunBatchComposer();
  renderCases(latestTestCases);
}

function moveBatchCase(caseId, direction) {
  const index = selectedBatchCases.findIndex((item) => item.case_id === caseId);
  const target = index + direction;
  if (index < 0 || target < 0 || target >= selectedBatchCases.length) return;
  [selectedBatchCases[index], selectedBatchCases[target]] = [selectedBatchCases[target], selectedBatchCases[index]];
  renderRunBatchComposer();
}

function renderRunBatchComposer() {
  if (!els.runBatchCaseList) return;
  els.runBatchSelectedCount.textContent = String(selectedBatchCases.length);
  if (!selectedBatchCases.length) {
    els.runBatchCaseList.innerHTML = '<div class="empty-state"><strong>还没有选择用例</strong><span>从下方用例卡片点击“加入跑测”。</span></div>';
    return;
  }
  const targetPlatform = els.runBatchPlatform.value;
  els.runBatchCaseList.innerHTML = selectedBatchCases.map((selection, index) => {
    const testCase = latestTestCases.find((item) => item.id === selection.case_id);
    if (!testCase) return "";
    const compatible = batchCaseSupportsPlatform(testCase, targetPlatform);
    return `
      <article class="run-batch-case-item ${compatible ? "" : "incompatible"}" draggable="true" data-batch-case="${escapeHtml(testCase.id)}">
        <div class="run-batch-order"><strong>${index + 1}</strong><button type="button" data-batch-move="up" ${index === 0 ? "disabled" : ""}>↑</button><button type="button" data-batch-move="down" ${index === selectedBatchCases.length - 1 ? "disabled" : ""}>↓</button></div>
        <div class="run-batch-case-main"><strong>${escapeHtml(testCase.name)}</strong><span>${escapeHtml(targetPlatform === "windows" ? "Windows" : "Android")} · ${escapeHtml(testCase.map_name || "MinimalWorld / 用例内固定场景")}</span>${compatible ? "" : `<em>不支持 ${escapeHtml(targetPlatform === "windows" ? "Windows" : "Android")}</em>`}</div>
        <label><span>重复</span><input data-batch-field="repeat_count" type="number" min="1" max="20" placeholder="默认" value="${escapeHtml(selection.repeat_count)}" /></label>
        <label><span>超时</span><input data-batch-field="timeout_seconds" type="number" min="10" max="21600" placeholder="默认" value="${escapeHtml(selection.timeout_seconds)}" /></label>
        <label><span>重试</span><input data-batch-field="retry_count" type="number" min="0" max="5" placeholder="默认" value="${escapeHtml(selection.retry_count)}" /></label>
        <button class="secondary-button run-batch-remove" type="button" data-batch-remove aria-label="移除">×</button>
      </article>`;
  }).join("");
}

function runBatchPayload(execute = true) {
  const form = new FormData(els.runBatchForm);
  const platform = String(form.get("platform") || "android");
  const numberOrUndefined = (value) => value === "" || value == null ? undefined : Number(value);
  return {
    name: String(form.get("name") || "Lyra 自定义跑测").trim(),
    target: {
      platform,
      device_id: platform === "android" ? String(form.get("device_id") || "demo-device-001").trim() : "local-windows",
      package_name: els.packageInput.value,
      install_policy: platform === "android" ? String(form.get("install_policy") || "never") : "never",
    },
    execution: {
      repeat_count: Number(form.get("repeat_count") || 1),
      stop_on_failure: form.get("stop_on_failure") === "on",
      default_retry_count: Number(form.get("retry_count") || 0),
      default_timeout_seconds: Number(form.get("timeout_seconds") || 600),
      case_interval_seconds: Number(form.get("case_interval_seconds") || 0),
      priority: 50,
    },
    collection: {
      performance_tool: String(form.get("performance_tool") || "none"),
      screenshot_on_failure: true,
      collect_logs: true,
      record_video: false,
    },
    cases: selectedBatchCases.map((item, index) => ({
      case_id: item.case_id,
      order: index + 1,
      enabled: true,
      repeat_count: numberOrUndefined(item.repeat_count),
      timeout_seconds: numberOrUndefined(item.timeout_seconds),
      retry_count: numberOrUndefined(item.retry_count),
    })),
    execute,
  };
}

function renderRunBatchPreview(preview) {
  const resolved = preview.resolved_config || {};
  const cases = resolved.cases || [];
  els.runBatchPreview.innerHTML = `<strong>配置有效：${Number(preview.atomic_run_count)} 个原子 Run</strong><span>${cases.map((item, index) => `${index + 1}. ${escapeHtml(item.case_name)} × ${Number(item.repeat_count)}`).join("　")}</span><small>地图和 RunFilter 来自现有 Case，已冻结到本次配置快照。</small>`;
}

function renderRunBatches(payload) {
  if (!els.runBatchHistory) return;
  latestRunBatches = Array.isArray(payload) ? payload : payload.items || [];
  if (!latestRunBatches.length) {
    els.runBatchHistory.innerHTML = '<p class="step">还没有跑测批次。</p>';
    return;
  }
  els.runBatchHistory.innerHTML = latestRunBatches.slice(0, 8).map((batch) => {
    const counts = batch.counts || {};
    const progress = (batch.items || []).map((item) => `<span class="status ${statusClass(item.status)}">${escapeHtml(item.sequence_number)} · ${escapeHtml(item.case_name)}：${escapeHtml(statusText(item.status))}</span>`).join("");
    const batchPlatform = batch.target_platform === "windows" ? "Windows" : platformLabel(batch.target_platform);
    return `<article class="run-batch-history-item"><div><strong>${escapeHtml(batch.name)}</strong><span>${escapeHtml(batchPlatform)} · ${escapeHtml(batch.device_id)} · ${escapeHtml(batch.config_hash.slice(0, 10))}</span></div><span class="status ${statusClass(batch.status)}">${escapeHtml(statusText(batch.status))}</span><p>${escapeHtml(batch.summary)}</p><div class="run-batch-progress">${progress}</div>${["queued", "running"].includes(batch.status) ? `<button class="secondary-button" type="button" data-cancel-run-batch="${escapeHtml(batch.id)}">取消整批</button>` : ""}<small>通过 ${Number(counts.passed || 0)} / 失败 ${Number(counts.failed || 0)} / 待执行 ${Number(counts.pending || 0) + Number(counts.queued || 0)}</small></article>`;
  }).join("");
}

async function openTrace(tracePath, button) {
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = "打开中";
  try {
    const result = await getJson("/api/unreal-insights/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: tracePath }),
    });
    if (!result.opened && result.download_url) {
      window.location.assign(result.download_url);
    }
    button.textContent = result.opened ? "已打开" : "已下载";
    setTimeout(() => {
      button.disabled = false;
      button.textContent = originalText;
    }, 1200);
  } catch (error) {
    button.disabled = false;
    button.textContent = "打开失败";
    alert(`打开 Unreal Insights 失败：${error.message}`);
    setTimeout(() => {
      button.textContent = originalText;
    }, 1800);
  }
}

async function openArtifact(artifactPath, button) {
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = "Opening";
  try {
    const result = await getJson("/api/artifacts/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: artifactPath }),
    });
    if (!result.opened && result.download_url) {
      window.location.assign(result.download_url);
    }
    button.textContent = result.opened ? "Opened" : "Downloaded";
    setTimeout(() => {
      button.disabled = false;
      button.textContent = originalText;
    }, 1200);
  } catch (error) {
    button.disabled = false;
    button.textContent = "打开失败";
    alert(`打开产物失败：${error.message}`);
    setTimeout(() => {
      button.textContent = originalText;
    }, 1800);
  }
}

function renderDevices(devices, updateSelection = true) {
  if (updateSelection) lastDeviceHealthDevices = devices;
  els.deviceCount.textContent = devices.length + 2;
  const androidHtml = devices.length
    ? devices
        .map(
          (device) => `
      <article class="device">
        <strong>${escapeHtml(device.model)}</strong>
        <span>${escapeHtml(device.id)}</span><br />
        <span>Android ${escapeHtml(device.android_version)} / ${escapeHtml(device.state)} / ${escapeHtml(device.source)}</span>
        ${deviceHealthHtml(device)}
      </article>
    `,
        )
        .join("")
    : '<p class="step">暂未发现 Android 设备。</p>';
  const windowsHtml = `
      <article class="device">
        <strong>Windows Client 本机</strong>
        <span>${LOCAL_WINDOWS_CLIENT_ID}</span><br />
        <span>Windows Client / local / ready</span>
      </article>
      <article class="device">
        <strong>Windows Server 本机</strong>
        <span>${LOCAL_WINDOWS_SERVER_ID}</span><br />
        <span>Windows Server + Client / local / ready</span>
      </article>
    `;
  els.deviceList.innerHTML = androidHtml + windowsHtml;

  if (!updateSelection) return;

  const preferredDevice = devices.find((device) => device.source === "adb" && device.state === "device");
  if (preferredDevice) {
    selectedDeviceId = preferredDevice.id;
    els.deviceIdInput.value = preferredDevice.id;
    els.automationDeviceInput.value = preferredDevice.id;
  } else {
    selectedDeviceId = "";
    if (els.deviceIdInput.value.startsWith("demo-")) els.deviceIdInput.value = "";
    if (els.automationDeviceInput.value.startsWith("demo-")) els.automationDeviceInput.value = "";
  }
  if (els.chaosAndroidDevices) {
    els.chaosAndroidDevices.innerHTML = devices.filter((device) => device.state === "device")
      .map((device) => `<option value="${escapeHtml(device.id)}">${escapeHtml(device.model || device.id)}</option>`).join("");
  }
  if (els.chaosAndroidDevice && !els.chaosAndroidDevice.value.trim() && selectedDeviceId) {
    els.chaosAndroidDevice.value = selectedDeviceId;
  }
}

function renderRuns(runs) {
  if (!runs.length) {
    els.runList.innerHTML = '<p class="step">还没有基础任务，先启动一次 smoke test。</p>';
    return;
  }

  els.runList.innerHTML = runs
    .map((run) => {
      const steps = (run.steps || []).map((step) => `<div class="step">${escapeHtml(step.name)}: ${escapeHtml(step.detail)}</div>`).join("");
      const avgFps = average(run.performance.map((sample) => sample.fps));
      return `
        <article class="run">
          <div class="panel-head compact">
            <strong>${escapeHtml(run.name)}</strong>
            <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
          </div>
          <div class="meta-line">${escapeHtml(platformLabel(run.target_platform || "android"))} / ${escapeHtml(run.device_id)} / ${escapeHtml(run.map_name)} / 平均 FPS ${escapeHtml(avgFps)}</div>
          ${steps}
        </article>
      `;
    })
    .join("");
}

function executionKindLabel(kind) {
  const labels = {
    basic_run: "基础任务",
    automation_run: "自动化测试",
    buildgraph_run: "BuildGraph",
    test_case_run: "测试用例",
    ci_pipeline: "CI 编排",
  };
  return labels[kind] || kind;
}

function executionTargetLabel(job) {
  if (job.target_platform === "coordinator") return "CI 协调器";
  if (job.target_id?.startsWith("android:")) return `Android / ${job.target_id.slice(8)}`;
  if (job.target_id === "windows:client") return "Windows Client";
  if (job.target_id === "windows:server") return "Windows Server";
  return job.target_id || job.target_platform || "未指定";
}

function performanceChartsForRun(run) {
  const perf = run?.performance_summary || {};
  return perf.performance_charts
    || perf.standard_summary?.performance_charts
    || [perf.performance_chart || perf.standard_summary?.performance_chart].filter(Boolean);
}

function displayMetricValue(value, unit = "") {
  if (value === null || value === undefined || value === "") return "未采集";
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? `${number}${unit}` : "未采集";
}

function runDurationText(run) {
  if (!run?.started_at || !run?.finished_at) return ["passed", "failed", "skipped", "canceled"].includes(run?.status) ? "—" : "执行中";
  const duration = (Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000;
  if (!Number.isFinite(duration) || duration < 0) return "—";
  return duration >= 60 ? `${Math.floor(duration / 60)}分${Math.round(duration % 60)}秒` : `${duration.toFixed(1)}秒`;
}

function renderCurrentCaseRun(run) {
  if (!els.caseRunList) return;
  if (!run) {
    els.caseRunList.innerHTML = '<p class="step">运行测试用例后，这里会显示本次执行状态。</p>';
    return;
  }
  const summary = normalizedPerformanceSummary(run.performance_summary || {});
  const metrics = summary.metrics;
  els.caseRunList.innerHTML = `
    <article class="run current-case-run-card">
      <div class="panel-head compact">
        <div><strong>${escapeHtml(run.case_name || run.id)}</strong><div class="meta-line">${escapeHtml(platformLabel(run.target_platform))} / ${escapeHtml(displayDeviceId(run))}</div></div>
        <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
      </div>
      <div class="current-run-summary-grid">
        <div><span>执行耗时</span><strong>${escapeHtml(runDurationText(run))}</strong></div>
        <div><span>平均 FPS</span><strong>${escapeHtml(displayMetricValue(metrics.avg_fps))}</strong></div>
        <div><span>FrameTime</span><strong>${escapeHtml(displayMetricValue(metrics.avg_frame_time_ms, "ms"))}</strong></div>
        <div><span>GPUTime</span><strong>${escapeHtml(displayMetricValue(metrics.gpu_ms, "ms"))}</strong></div>
      </div>
      <p class="current-run-result">${escapeHtml(run.result_summary || (run.status === "queued" ? "等待 Worker 领取任务。" : "测试正在执行。"))}</p>
      <div class="button-row"><button class="primary-button" type="button" data-view-execution-run="${escapeHtml(run.id)}">在执行监控中查看详情</button></div>
    </article>`;
}

function renderExecutionRunDetail(run, job) {
  if (!els.executionRunDetail || !run) return;
  const perf = run.performance_summary || {};
  const normalized = normalizedPerformanceSummary(perf);
  const metrics = normalized.metrics;
  const server = normalized.server;
  const artifacts = normalized.artifacts;
  const charts = performanceChartsForRun(run);
  const chartSlots = [
    { target: "frame_time", title: "FrameTime 趋势与关键指标叠加图" },
    { target: "gpu_time", title: "GPUTime 趋势与关键指标叠加图" },
  ].map((slot) => ({ ...slot, chartIndex: charts.findIndex((chart) => chart?.target_series_id === slot.target) }));
  const terminal = ["passed", "failed", "skipped", "canceled"].includes(run.status);
  const csvFiles = artifacts.csv_paths || [];
  const reportFiles = artifacts.perf_report_paths || [];
  const traceFiles = artifacts.trace_paths || [];
  const rawLogs = [artifacts.raw_log_path].filter(Boolean);
  const jobError = job?.error ? `<div class="execution-error">${escapeHtml(job.error)}</div>` : "";
  els.executionDetailState.textContent = statusText(run.status);
  els.executionRunDetail.innerHTML = `
    <section class="execution-detail-hero">
      <div><p class="section-kicker">${escapeHtml(run.id)}</p><h3>${escapeHtml(run.case_name || run.id)}</h3><p>${escapeHtml(run.result_summary || "暂无结果摘要。")}</p></div>
      <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
    </section>
    <div class="execution-detail-meta">
      <div><span>目标</span><strong>${escapeHtml(platformLabel(run.target_platform))} / ${escapeHtml(displayDeviceId(run))}</strong></div>
      <div><span>开始时间</span><strong>${escapeHtml(run.started_at || "—")}</strong></div>
      <div><span>执行耗时</span><strong>${escapeHtml(runDurationText(run))}</strong></div>
      <div><span>Worker</span><strong>${escapeHtml(job?.lease_owner || (terminal ? "已释放" : "等待分配"))}</strong></div>
    </div>
    ${jobError}
    <section class="execution-metric-section">
      <div class="detail-section-head"><strong>性能摘要</strong><span class="soft-label">${escapeHtml(perf.tool || "未启用性能采集")}</span></div>
      <div class="case-metric-grid execution-metric-grid">
        <div><span>平均 FPS</span><strong>${escapeHtml(displayMetricValue(metrics.avg_fps))}</strong></div>
        <div><span>平均 FrameTime</span><strong>${escapeHtml(displayMetricValue(metrics.avg_frame_time_ms, "ms"))}</strong></div>
        <div><span>P95 FrameTime</span><strong>${escapeHtml(displayMetricValue(metrics.p95_frame_time_ms, "ms"))}</strong></div>
        <div><span>GameThreadTime</span><strong>${escapeHtml(displayMetricValue(metrics.game_thread_ms, "ms"))}</strong></div>
        <div><span>RenderThreadTime</span><strong>${escapeHtml(displayMetricValue(metrics.render_thread_ms, "ms"))}</strong></div>
        <div><span>GPUTime</span><strong>${escapeHtml(displayMetricValue(metrics.gpu_ms, "ms"))}</strong></div>
        <div><span>CPU</span><strong>${escapeHtml(displayMetricValue(metrics.cpu_percent, "%"))}</strong></div>
        <div><span>内存</span><strong>${escapeHtml(displayMetricValue(metrics.memory_mb, "MB"))}</strong></div>
      </div>
      ${Number(server.tick_ms || 0) > 0 ? `<p class="step">服务器：${escapeHtml(metricText("Tick", server.tick_ms, "ms"))} / ${escapeHtml(metricText("CPU", server.cpu_percent, "%"))} / ${escapeHtml(metricText("内存", server.memory_mb, "MB"))}</p>` : ""}
    </section>
    <section class="execution-chart-section">
      <div class="detail-section-head"><strong>逐帧性能图</strong><span class="soft-label">自动生成</span></div>
      ${chartSlots.map((slot) => slot.chartIndex >= 0
        ? `<div class="performance-trend" data-execution-chart-index="${slot.chartIndex}"></div>`
        : `<div class="empty-state compact chart-empty-state"><strong>${escapeHtml(slot.title)}</strong><span>${terminal ? "对应指标未采集，无法绘图；缺失值不会用 0 补齐。" : "测试完成并解析性能数据后自动生成。"}</span></div>`).join("")}
    </section>
    <section class="execution-artifact-section">
      <div class="detail-section-head"><strong>Trace、日志与报告</strong><span class="soft-label">${traceFiles.length + csvFiles.length + reportFiles.length + rawLogs.length} 个产物</span></div>
      ${renderTraceActions(traceFiles)}
      ${renderArtifactActions(csvFiles, reportFiles)}
      ${rawLogs.length ? renderReportArtifactList(rawLogs.map((path) => ({ path, action: "artifact", label: `原始日志：${shortPath(path)}` })), "") : ""}
      ${!traceFiles.length && !csvFiles.length && !reportFiles.length && !rawLogs.length ? '<p class="step">暂无执行产物。</p>' : ""}
      <div class="button-row execution-detail-actions">
        <button class="secondary-button" type="button" data-open-run-report="${escapeHtml(run.id)}">打开完整报告</button>
        ${!String(run.device_id || "").startsWith("demo-") && Number(metrics.sample_count || 0) > 0 ? `<button class="secondary-button" type="button" data-promote-baseline="${escapeHtml(run.id)}">设为性能基线</button>` : ""}
      </div>
    </section>`;
  els.executionRunDetail.querySelectorAll("[data-execution-chart-index]").forEach((container) => {
    mountPerformanceTrendChart(container, charts[Number(container.dataset.executionChartIndex)]);
  });
}

async function loadExecutionRunDetail(runId) {
  if (!runId || !els.executionRunDetail) return;
  els.executionRunDetail.innerHTML = '<p class="step">正在加载测试用例详情...</p>';
  try {
    const run = await getJson(`/api/test-case-runs/${encodeURIComponent(runId)}`);
    if (activeExecutionRunId !== runId) return;
    const job = latestExecutionJobs.find((item) => executionRunIdForJob(item) === runId);
    renderExecutionRunDetail(run, job);
  } catch (error) {
    if (activeExecutionRunId === runId) {
      els.executionRunDetail.innerHTML = `<p class="step">详情加载失败：${escapeHtml(error.message)}</p>`;
    }
  }
}

function renderExecutionRunSelection() {
  if (!els.executionRunDetail) return;
  if (!activeExecutionRunId) {
    activeExecutionRunId = executionRunIdForJob(latestExecutionJobs[0]);
  }
  if (!activeExecutionRunId) {
    els.executionDetailState.textContent = "请选择任务";
    els.executionRunDetail.innerHTML = '<div class="empty-state"><strong>还没有测试任务</strong><span>从用例执行页面启动测试后，结果会自动出现在这里。</span></div>';
    return;
  }
  const run = latestCaseRuns.find((item) => item.id === activeExecutionRunId);
  const job = latestExecutionJobs.find((item) => executionRunIdForJob(item) === activeExecutionRunId);
  if (run) {
    renderExecutionRunDetail(run, job);
  } else {
    loadExecutionRunDetail(activeExecutionRunId);
  }
}

function renderExecutionData(jobPage, leases) {
  const jobs = (jobPage?.items || []).filter((job) => job.kind === "test_case_run");
  if (!activeExecutionRunId) activeExecutionRunId = executionRunIdForJob(jobs[0]);
  const jobIds = new Set(jobs.map((job) => job.id));
  const activeLeases = (leases || []).filter((lease) => jobIds.has(lease.job_id));
  latestExecutionJobs = jobs;
  els.executionTotalCount.textContent = jobPage?.total || 0;
  els.executionQueuedCount.textContent = jobs.filter((job) => job.status === "queued").length;
  els.executionRunningCount.textContent = jobs.filter((job) => job.status === "running").length;
  els.executionLeaseCount.textContent = activeLeases.length;

  els.executionJobList.innerHTML = jobs.length
    ? jobs.map((job) => {
      const active = ["queued", "running"].includes(job.status);
      const runId = executionRunIdForJob(job);
      const run = latestCaseRuns.find((item) => item.id === runId);
      const error = job.error ? `<div class="execution-error">${escapeHtml(job.error)}</div>` : "";
      return `
        <article class="run execution-job ${runId === activeExecutionRunId ? "selected" : ""}">
          <div class="panel-head compact">
            <div>
              <strong>${escapeHtml(run?.case_name || job.payload?.case?.name || executionKindLabel(job.kind))}</strong>
              <div class="meta-line">${escapeHtml(executionTargetLabel(job))}</div>
            </div>
            <span class="status ${statusClass(job.status)}">${escapeHtml(statusText(job.status))}</span>
          </div>
          <div class="execution-job-grid">
            <span>任务 ${escapeHtml(job.id.slice(0, 8))}</span>
            <span>尝试 ${escapeHtml(job.attempt)} / ${escapeHtml(job.max_attempts)}</span>
            <span>Worker ${escapeHtml(job.lease_owner || "等待分配")}</span>
            <span>更新 ${escapeHtml(job.updated_at || "-")}</span>
          </div>
          ${error}
          <div class="button-row">
            <button class="secondary-button" type="button" data-open-execution-run="${escapeHtml(runId)}">查看详情</button>
            ${active ? `<button class="secondary-button execution-cancel-button" type="button" data-cancel-execution-job="${escapeHtml(job.id)}">取消任务</button>` : ""}
          </div>
        </article>
      `;
    }).join("")
    : '<p class="step">还没有执行任务。</p>';

  els.executionResourceList.innerHTML = activeLeases.length
    ? activeLeases.map((lease) => `
      <article class="run execution-lease">
        <div class="panel-head compact">
          <strong>${escapeHtml(lease.target_id)}</strong>
          <span class="status running">占用中</span>
        </div>
        <div class="meta-line">任务 ${escapeHtml(lease.job_id.slice(0, 8))}</div>
        <div class="meta-line">Worker ${escapeHtml(lease.worker_id)}</div>
        <div class="meta-line">租约到期 ${escapeHtml(lease.expires_at)}</div>
      </article>
    `).join("")
    : '<p class="step">当前没有被占用的执行资源。</p>';
  renderExecutionRunSelection();
}

function renderSummary(summary) {
  els.totalRuns.textContent = summary.total;
  els.passedRuns.textContent = summary.passed;
  els.failedRuns.textContent = summary.failed;
  if (els.skippedRuns) {
    els.skippedRuns.textContent = `${summary.skipped || 0} / ${summary.canceled || 0}`;
  }
  els.passRate.textContent = `${summary.pass_rate}%`;
}

function renderProject(project) {
  els.projectName.textContent = project.name;
  els.projectPackage.textContent = project.package_name;
  els.projectApk.textContent = project.exists.android_apk ? "已找到" : "未找到";
  els.packageInput.value = project.package_name;
  if (!els.mapInput.value) {
    els.mapInput.value = project.default_map;
  }
}

function renderMaps(maps, defaultMap) {
  projectMaps = maps;
  const hasDefault = maps.some((map) => map.asset_path === defaultMap);
  const options = [
    ...(hasDefault ? [] : [{ asset_path: defaultMap, group: "Default", name: defaultMap }]),
    ...maps,
  ]
    .map((map) => `<option value="${escapeHtml(map.asset_path)}">${escapeHtml(map.group)} / ${escapeHtml(map.name)}</option>`)
    .join("");
  const currentSmokeMap = els.mapInput.value || defaultMap;
  const currentRecordingMap = els.recordingMapInput.value || defaultMap;
  const currentLoadMap = els.loadTestMap?.value || defaultMap;
  const currentSceneLayerMap = els.sceneLayerMap?.value || SCENE_LAYER_MAP;
  els.mapInput.innerHTML = options;
  els.recordingMapInput.innerHTML = options;
  els.mapInput.value = maps.some((map) => map.asset_path === currentSmokeMap) ? currentSmokeMap : defaultMap;
  els.recordingMapInput.value = maps.some((map) => map.asset_path === currentRecordingMap)
    ? currentRecordingMap
    : defaultMap;
  if (els.loadTestMap) {
    els.loadTestMap.innerHTML = options;
    els.loadTestMap.value = maps.some((map) => map.asset_path === currentLoadMap)
      ? currentLoadMap
      : defaultMap;
  }
  if (els.sceneLayerMap) {
    els.sceneLayerMap.innerHTML = options;
    els.sceneLayerMap.value = maps.some((map) => map.asset_path === currentSceneLayerMap)
      ? currentSceneLayerMap
      : maps.some((map) => map.asset_path === SCENE_LAYER_MAP)
        ? SCENE_LAYER_MAP
        : defaultMap;
  }
}

function renderSceneLayerCaseOptions(testCases) {
  if (!els.sceneLayerCase) return;
  const previous = els.sceneLayerCase.value;
  const recordedCases = (testCases || []).filter((testCase) =>
    testCase.framework === "recorded_input"
    && testCase.status === "ready"
    && (testCase.target_platforms || []).some((platform) => ["windows", "windows_client"].includes(platform))
  );
  els.sceneLayerCase.innerHTML = recordedCases.length
    ? recordedCases.map((testCase, index) => `<option value="${escapeHtml(testCase.id)}">${index === 0 ? "最新 · " : ""}${escapeHtml(testCase.name)} · ${escapeHtml(testCase.map_name || "未指定地图")}</option>`).join("")
    : '<option value="">没有可用的 Windows 录制用例</option>';
  if (recordedCases.some((testCase) => testCase.id === previous)) {
    els.sceneLayerCase.value = previous;
  }
}

function renderCaseCategories(categories) {
  caseCategories = categories || [];
  ensureCaseFilterControls();
  if (!els.caseCategoryFilter) {
    return;
  }
  const currentValue = activeCaseCategory || "all";
  els.caseCategoryFilter.innerHTML = [
    '<option value="all">全部分类</option>',
    ...caseCategories.map((category) => `<option value="${escapeHtml(category.id)}">${escapeHtml(category.name)}</option>`),
  ].join("");
  els.caseCategoryFilter.value = caseCategories.some((category) => category.id === currentValue) ? currentValue : "all";
  activeCaseCategory = els.caseCategoryFilter.value;
  updateCaseCapabilityOptions();
}

function categoryOptions(selectedId) {
  return caseCategories
    .map(
      (category) =>
        `<option value="${escapeHtml(category.id)}" ${category.id === selectedId ? "selected" : ""}>${escapeHtml(
          category.name,
        )}</option>`,
    )
    .join("");
}

function mapOptions(selectedMap) {
  const options = projectMaps.length
    ? projectMaps.map((map) => ({ value: map.asset_path, label: `${map.group} / ${map.name}` }))
    : [{ value: selectedMap || "", label: selectedMap || "默认地图" }];
  if (selectedMap && !options.some((item) => item.value === selectedMap)) {
    options.unshift({ value: selectedMap, label: selectedMap });
  }
  return options
    .map(
      (map) =>
        `<option value="${escapeHtml(map.value)}" ${map.value === selectedMap ? "selected" : ""}>${escapeHtml(
          map.label,
        )}</option>`,
    )
    .join("");
}

function platformCheckboxes(platforms) {
  const selected = new Set(platforms || []);
  const available = [
    ["android", "Android"],
    ["windows", "Windows Client"],
    ["windows_server", "Windows Server 联机"],
  ];
  return available
    .map(
      ([value, label]) => `
        <label class="check-row">
          <input type="checkbox" name="target_platforms" value="${value}" ${selected.has(value) ? "checked" : ""} />
          <span>${label}</span>
        </label>
      `,
    )
    .join("");
}

function renderExecutionConfigs(configs, testCase) {
  if (!configs || !configs.length) {
    return '<p class="step">还没有单独的执行配置。</p>';
  }
  return configs
    .map(
      (config) => {
        const minimalWorld = isMinimalWorldCase(testCase);
        const rows = [
          { label: "平台", value: minimalWorld ? "本机 Unreal Editor" : platformLabel(config.target_platform) },
          { label: "Suite", value: config.suite_id || "默认" },
          { label: "RunTest", value: config.run_filter || "未配置", code: true },
          { label: "运行环境", value: minimalWorld ? "MinimalWorld · NullRHI · NoSound" : "" },
          { label: "地图", value: minimalWorld ? "不加载业务地图" : (config.map_name || "默认地图"), code: true },
          { label: "客户端", value: minimalWorld ? "" : (config.client_count ? String(config.client_count) : "") },
          { label: "服务器", value: minimalWorld ? "" : (config.server_address || "") },
        ];
        return `
        <div class="execution-config-row">
          ${renderCaseInfoRows(rows, { compact: true })}
        </div>
      `;
      },
    )
    .join("");
}

function renderCaseHistorySummary(testCase, runs) {
  const stats = caseRunStats(testCase.id, runs);
  if (!runs.length) {
    return '<p class="step">这个用例还没有执行记录。</p>';
  }
  const latest = stats.latest;
  return `
    <div class="case-metric-grid">
      <div><span>最近结果</span><strong>${statusText(latest.status)}</strong></div>
      <div><span>历史通过率</span><strong>${stats.passRate === null ? "暂无" : `${stats.passRate}%`}</strong></div>
      <div><span>通过 / 失败 / 跳过</span><strong>${stats.passed} / ${stats.failed} / ${stats.skipped}</strong></div>
    </div>
    <div class="step">最近一次：${escapeHtml(latest.target_platform)} / ${displayDeviceId(latest)} / ${escapeHtml(
      latest.started_at,
    )}</div>
    <div class="step">${escapeHtml(latest.result_summary || "")}</div>
  `;
}

function renderCaseInfoRows(rows, options = {}) {
  const className = options.compact ? "case-info-list compact" : "case-info-list";
  return `
    <div class="${className}">
      ${rows
        .filter((row) => row && row.value !== undefined && row.value !== null && String(row.value).trim() !== "")
        .map(
          (row) => `
            <div class="case-info-row">
              <span>${escapeHtml(row.label)}</span>
              <strong class="${row.code ? "case-code-value" : ""}" title="${escapeHtml(String(row.title || row.value))}">
                ${escapeHtml(String(row.value))}
              </strong>
            </div>
          `,
        )
        .join("")}
    </div>
  `;
}

function renderCaseDetail(testCase, runs = []) {
  ensureCaseDetailDrawer();
  const tags = (testCase.tags || []).join(", ");
  const targetPlatforms = (testCase.target_platforms || []).map(platformLabel).join("、") || "未配置";
  const assumptions = testCase.assumptions || [];
  const detailRows = [
    { label: "用例 ID", value: testCase.id, code: true },
    { label: "框架", value: testCase.framework },
    { label: "Suite", value: testCase.suite },
    { label: "分类", value: testCase.category?.name || testCase.category_id || "未分类" },
    { label: "运行平台", value: targetPlatforms },
    { label: "RunTest", value: testCase.run_filter || "未配置", code: true },
    { label: "Automation Path", value: testCase.automation_path || "未配置", code: true },
    { label: "执行方式", value: isMinimalWorldCase(testCase) ? "MinimalWorld Editor（无地图、Bot、性能采集）" : "场景执行" },
    { label: "地图", value: isMinimalWorldCase(testCase) ? "" : (testCase.map_name || "默认地图"), code: true },
    { label: "标签", value: tags || "暂无" },
    { label: "前置条件", value: assumptions.join("；") },
    { label: "跳过原因", value: testCase.skip_reason || "" },
  ];
  els.caseDetailContent.innerHTML = `
    <form id="caseDetailForm" class="case-detail-form">
      <input type="hidden" name="id" value="${escapeHtml(testCase.id)}" />
      <section class="detail-section">
        <div class="detail-section-head">
          <strong>基本信息</strong>
          <span class="status ${statusClass(testCase.status)}">${statusText(testCase.status)}</span>
        </div>
        ${renderCaseInfoRows(detailRows)}
        <label>
          <span>名称</span>
          <input name="name" value="${escapeHtml(testCase.name)}" required />
        </label>
        <label>
          <span>描述</span>
          <textarea name="description" rows="4">${escapeHtml(testCase.description)}</textarea>
        </label>
        <div class="form-grid two">
          <label>
            <span>分类</span>
            <select name="category_id">${categoryOptions(testCase.category_id)}</select>
          </label>
          <label>
            <span>状态</span>
            <select name="status">
              ${["ready", "draft", "needs_repackaging", "skipped"]
                .map(
                  (status) =>
                    `<option value="${status}" ${testCase.status === status ? "selected" : ""}>${statusText(status)}</option>`,
                )
                .join("")}
            </select>
          </label>
        </div>
        ${isMinimalWorldCase(testCase) ? '<input type="hidden" name="map_name" value="" />' : `
          <label>
            <span>地图</span>
            <select name="map_name">${mapOptions(testCase.map_name)}</select>
          </label>
        `}
        <fieldset class="platform-fieldset">
          <legend>支持平台</legend>
          <div class="platform-check-grid">${platformCheckboxes(testCase.target_platforms)}</div>
        </fieldset>
        <label>
          <span>标签</span>
          <input name="tags" value="${escapeHtml(tags)}" />
        </label>
      </section>

      <section class="detail-section">
        <div class="detail-section-head">
          <strong>最近执行</strong>
        </div>
        ${renderCaseHistorySummary(testCase, runs)}
      </section>

      <section class="detail-section">
        <div class="detail-section-head">
          <strong>执行配置</strong>
        </div>
        ${renderExecutionConfigs(testCase.execution_configs || [], testCase)}
      </section>

      <div class="drawer-actions">
        <button class="primary-button" type="submit">保存修改</button>
        <button class="secondary-button" type="button" data-close-case-detail>取消</button>
        <button class="danger-button drawer-delete-button" type="button" data-delete-case-detail="${escapeHtml(
          testCase.id,
        )}">删除用例</button>
      </div>
    </form>
  `;
}

function openCaseDetailDrawer() {
  ensureCaseDetailDrawer();
  els.caseDetailDrawer.hidden = false;
  els.caseDetailOverlay.hidden = false;
  requestAnimationFrame(() => {
    els.caseDetailDrawer.classList.add("open");
    els.caseDetailOverlay.classList.add("open");
  });
}

function closeCaseDetailDrawer() {
  if (!els.caseDetailDrawer || !els.caseDetailOverlay) {
    return;
  }
  els.caseDetailDrawer.classList.remove("open");
  els.caseDetailOverlay.classList.remove("open");
  activeCaseDetailId = "";
  setTimeout(() => {
    els.caseDetailDrawer.hidden = true;
    els.caseDetailOverlay.hidden = true;
  }, 180);
}

async function openCaseDetail(caseId) {
  activeCaseDetailId = caseId;
  ensureCaseDetailDrawer();
  els.caseDetailDrawer.querySelector(".section-kicker").textContent = "用例详情";
  els.caseDetailDrawer.querySelector(".drawer-head h2").textContent = "用例详情";
  els.caseDetailContent.innerHTML = '<p class="step">正在加载用例详情...</p>';
  openCaseDetailDrawer();
  try {
    const [testCase, runPayload] = await Promise.all([
      getJson(`/api/test-cases/${encodeURIComponent(caseId)}`),
      getJson(`/api/test-case-runs?page=1&page_size=100&case_id=${encodeURIComponent(caseId)}`),
    ]);
    renderCaseDetail(testCase, runPayload.items || []);
  } catch (error) {
    els.caseDetailContent.innerHTML = `<p class="step">详情加载失败：${escapeHtml(error.message)}</p>`;
  }
}

async function openRunReport(runId) {
  activeCaseDetailId = null;
  ensureCaseDetailDrawer();
  els.caseDetailDrawer.querySelector(".section-kicker").textContent = "Report Center";
  els.caseDetailDrawer.querySelector(".drawer-head h2").textContent = "运行报告中心";
  els.caseDetailContent.innerHTML = '<p class="step">正在加载运行报告...</p>';
  openCaseDetailDrawer();
  try {
    const report = await getJson(`/api/test-case-runs/${encodeURIComponent(runId)}/report`);
    els.caseDetailContent.innerHTML = renderRunReport(report);
    const charts = performanceChartsForRun(report.run || {});
    els.caseDetailContent.querySelectorAll("[data-run-report-chart-index]").forEach((container) => {
      mountPerformanceTrendChart(container, charts[Number(container.dataset.runReportChartIndex)]);
    });
  } catch (error) {
    els.caseDetailContent.innerHTML = `<p class="step">报告加载失败：${escapeHtml(error.message)}</p>`;
  }
}

function renderCases(cases) {
  latestTestCases = cases.filter(
    (testCase) => !(testCase.tags || []).includes("editor-context") || isMinimalWorldCase(testCase),
  );
  const visibleCases = latestTestCases.filter(caseMatchesFilters);
  if (els.caseFilterSummary) {
    els.caseFilterSummary.textContent = `当前显示 ${visibleCases.length} / ${latestTestCases.length} 条用例`;
  }
  if (!visibleCases.length) {
    els.caseList.innerHTML = '<p class="step">当前分类下没有可执行的测试用例。</p>';
    return;
  }

  els.caseList.innerHTML = visibleCases
    .map((testCase) => {
      const minimalWorld = isMinimalWorldCase(testCase);
      const categoryName = testCase.category?.name || "未分类";
      const tags = testCase.tags || [];
      const targetPlatforms = testCase.target_platforms || [];
      const platformText = minimalWorld
        ? "本机 Editor"
        : (targetPlatforms.length ? targetPlatforms.map(platformLabel).join("、") : "未配置");
      const caseRuns = runsForCase(testCase.id);
      const stats = caseRunStats(testCase.id, caseRuns);
      const latest = stats.latest;
      const executionLabel = minimalWorld ? "MinimalWorld" : (testCase.framework === "recorded_input" ? "录制回放" : "场景测试");
      const visibleTags = tags.filter((tag) => !["cqtest", "editor-context", "minimal-world"].includes(tag)).slice(0, 2);
      return `
      <article class="case-card">
        <div class="case-card-head">
          <div>
            <strong class="case-title">${escapeHtml(testCase.name)}</strong>
            <div class="case-card-kicker">${escapeHtml(categoryName)} · ${escapeHtml(testCase.framework)}</div>
          </div>
          <span class="status ${statusClass(testCase.status)}">${statusText(testCase.status)}</span>
        </div>
        <p class="case-desc">${escapeHtml(testCase.description)}</p>
        <div class="case-summary-grid">
          <div><span>运行平台</span><strong>${escapeHtml(platformText)}</strong></div>
          <div><span>执行方式</span><strong>${escapeHtml(executionLabel)}</strong></div>
          <div><span>最近结果</span><strong class="summary-status summary-${statusClass(latest?.status || "none")}">${escapeHtml(
            latest ? statusText(latest.status) : "未运行",
          )}</strong></div>
          <div><span>历史通过率</span><strong>${stats.passRate === null ? "—" : `${stats.passRate}%`}</strong></div>
        </div>
        <div class="case-card-footer">
          <div class="tag-row">
            <span class="target-pill category-pill">${escapeHtml(categoryName)}</span>
            ${visibleTags.map((tag) => `<span class="target-pill">${escapeHtml(tag)}</span>`).join("")}
          </div>
          ${renderCaseActions(testCase)}
        </div>
      </article>
    `;
    })
    .join("");
}

function renderCaseRuns(payload) {
  const runs = Array.isArray(payload) ? payload : payload.items || [];
  const page = Array.isArray(payload) ? 1 : payload.page || 1;
  const totalPages = Array.isArray(payload) ? 1 : payload.total_pages || 1;
  const total = Array.isArray(payload) ? runs.length : payload.total || 0;

  if (!runs.length) {
    els.caseRunList.innerHTML = '<p class="step">还没有用例执行记录。</p>';
    return;
  }

  els.caseRunList.innerHTML = runs
    .map((run, runIndex) => {
      const perf = run.performance_summary || {};
      const performanceCharts = perf.performance_charts
        || perf.standard_summary?.performance_charts
        || [perf.performance_chart || perf.standard_summary?.performance_chart].filter(Boolean);
      const normalizedPerf = normalizedPerformanceSummary(perf);
      const metrics = normalizedPerf.metrics;
      const server = normalizedPerf.server;
      const artifacts = normalizedPerf.artifacts;
      const traceFiles = artifacts.trace_paths || [];
      const csvFiles = artifacts.csv_paths || [];
      const reportFiles = artifacts.perf_report_paths || [];
      const gauntletReportFiles = artifacts.gauntlet_report_path ? [artifacts.gauntlet_report_path] : [];
      const traceExtra = perf.trace_frame_count
        ? ` / Trace ${perf.trace_frame_count} frames / ${perf.trace_duration_seconds || 0}s`
        : "";
      const hasPerf =
        Number(metrics.sample_count || 0) > 0 ||
        Number(metrics.avg_fps || 0) > 0 ||
        Number(metrics.avg_frame_time_ms || 0) > 0 ||
        Number(metrics.cpu_percent || 0) > 0 ||
        traceFiles.length > 0 ||
        csvFiles.length > 0 ||
        reportFiles.length > 0 ||
        gauntletReportFiles.length > 0;
      const perfMetrics = [
        metricText("FPS", metrics.avg_fps),
        metricText("1% Low", metrics.one_percent_low_fps),
        metricText("P95 帧耗时", metrics.p95_frame_time_ms, "ms"),
        metricText("P99", metrics.p99_frame_time_ms, "ms"),
        metricText("GT", metrics.game_thread_ms, "ms"),
        metricText("RT", metrics.render_thread_ms, "ms"),
        metricText("GPU", metrics.gpu_ms, "ms"),
        `Hitch ${Number(metrics.hitch_count || 0)}`,
      ].join(" / ");
      const systemMetrics = [
        metricText("CPU", metrics.cpu_percent, "%"),
        metricText("内存", metrics.memory_mb, "MB"),
        metricText("峰值内存", metrics.memory_peak_mb, "MB"),
        metricText("温度", metrics.temperature_c, "℃"),
      ].join(" / ");
      const serverLine =
        Number(server.tick_ms || 0) > 0 || Number(server.cpu_percent || 0) > 0 || Number(server.memory_mb || 0) > 0
          ? `<div class="step">服务器：${metricText("Tick", server.tick_ms, "ms")} / ${metricText(
              "CPU",
              server.cpu_percent,
              "%",
            )} / ${metricText("内存", server.memory_mb, "MB")}</div>`
          : "";
      const perfLine = run.status === "skipped"
        ? `已跳过：${perf.skip_reason || run.result_summary.replace(/^Skipped:\s*/, "")}`
        : hasPerf
        ? `${perfMetrics}${traceExtra}`
        : "暂无性能采样";
      const toolLine = perf.tool
        ? `性能工具：${perf.tool}${perf.csv_frame_column ? ` / CSV 列 ${perf.csv_frame_column}` : ""}`
        : "";
      const assumptionsLine = Array.isArray(perf.assumptions) && perf.assumptions.length
        ? `<div class="step">前置条件：${perf.assumptions.map(escapeHtml).join("；")}</div>`
        : "";
      const budget = perf.performance_budget || {};
      const budgetConfigured = Object.values(budget).some((value) => value !== null && value !== "");
      const budgetLine = Object.keys(budget).length
        ? `<div class="step">性能预算：${budgetConfigured ? "已配置" : "待配置"}</div>`
        : "";
      const qualityLine = perf.data_quality
        ? `<div class="step">数据质量：${escapeHtml(perf.data_quality)}</div>`
        : "";
      const comparison = perf.baseline_comparison;
      const comparisonLine = comparison?.deltas
        ? `<div class="step">基线对比：${Object.entries(comparison.deltas).map(([key, value]) => `${escapeHtml(key)} ${Number(value.delta_percent) >= 0 ? "+" : ""}${escapeHtml(value.delta_percent)}%`).join(" / ")}</div>`
        : "";
      return `
      <article class="run">
        <div class="panel-head compact">
          <strong>${escapeHtml(run.case_name)}</strong>
          <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
        </div>
        <div class="meta-line">${escapeHtml(run.target_platform)} / ${escapeHtml(displayDeviceId(run))} / ${escapeHtml(run.started_at)}</div>
        <div class="perf-line">${escapeHtml(perfLine)}</div>
        ${hasPerf ? `<div class="step">${escapeHtml(systemMetrics)}</div>` : ""}
        ${serverLine}
        ${toolLine ? `<div class="step">${escapeHtml(toolLine)}</div>` : ""}
        ${artifacts.raw_log_path ? `<div class="step">原始日志：${escapeHtml(artifacts.raw_log_path)}</div>` : ""}
        ${artifacts.gauntlet_report_path ? `<div class="step">Gauntlet 报告：${escapeHtml(artifacts.gauntlet_report_path)}</div>` : ""}
        ${assumptionsLine}
        ${budgetLine}
        ${qualityLine}
        ${comparisonLine}
        ${performanceCharts.map((chart, chartIndex) => chart?.series?.length
          ? `<section class="performance-trend" data-performance-chart-run-index="${runIndex}" data-performance-chart-index="${chartIndex}"></section>`
          : "").join("")}
        ${renderTraceActions(traceFiles)}
        ${renderArtifactActions(csvFiles, [...reportFiles, ...gauntletReportFiles])}
        <div class="step">${escapeHtml(run.result_summary)}</div>
        <div class="button-row">
          <button class="secondary-button" type="button" data-open-run-report="${escapeHtml(run.id)}">报告中心</button>
          ${!String(run.device_id || "").startsWith("demo-") && hasPerf ? `<button class="secondary-button" type="button" data-promote-baseline="${escapeHtml(run.id)}">设为性能基线</button>` : ""}
          <button class="danger-button" type="button" data-delete-run="${escapeHtml(run.id)}">删除记录</button>
        </div>
      </article>
    `;
    })
    .join("") + `
      <div class="pagination">
        <button class="secondary-button" type="button" data-page-action="prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
        <span>第 ${page} / ${Math.max(totalPages, 1)} 页，共 ${total} 条</span>
        <button class="secondary-button" type="button" data-page-action="next" ${page >= totalPages ? "disabled" : ""}>下一页</button>
      </div>
    `;
  els.caseRunList.querySelectorAll("[data-performance-chart-run-index]").forEach((container) => {
    const run = runs[Number(container.dataset.performanceChartRunIndex)];
    const perf = run?.performance_summary || {};
    const charts = perf.performance_charts
      || perf.standard_summary?.performance_charts
      || [perf.performance_chart || perf.standard_summary?.performance_chart].filter(Boolean);
    mountPerformanceTrendChart(container, charts[Number(container.dataset.performanceChartIndex)]);
  });
}

function renderAgentTask(response) {
  if (!response || !response.task) {
    els.agentTaskDetail.innerHTML = '<p class="step">还没有生成任务。</p>';
    return;
  }
  const task = response.task;
  lastAgentTask = task;
  renderGenerationTaskSummary(task);
  if (task.status === "TESTSPEC_REVIEW_REQUIRED") {
    renderTestSpecReview(task);
    return;
  }
  if (task.status === "PATCH_REVIEW_REQUIRED") {
    renderPatchReview(task);
    return;
  }
  const draft = task.result?.draft;
  const validation = task.result?.validation;
  const implementation = task.result?.unreal_implementation;
  const artifacts = task.result?.artifacts || {};
  const patchGuard = task.result?.patch_guard;
  const humanReview = task.result?.human_review;
  const implementationPlan = task.result?.implementation_plan || {};
  const verification = task.result?.quality?.verification || task.result?.execution?.verification || {};
  const calls = response.tool_calls || [];
  const planModeText = {
    grounded_implementation: "证据约束实现",
    exploratory_implementation: "探索性实现",
  }[implementationPlan.mode] || implementationPlan.mode || "旧版计划";
  const planNodes = implementationPlan.execution_graph?.nodes || [];
  const resolvedPlanNodes = planNodes.filter((item) => item.status === "resolved").length;
  const openPlanGaps = (implementationPlan.unresolved_gaps || []).filter((item) => (item.status || "open") === "open");
  const exploration = implementationPlan.exploration || {};
  els.agentTaskDetail.innerHTML = `
    <article class="run">
      <div class="panel-head compact">
        <strong>${escapeHtml(task.message)}</strong>
        <span class="status ${statusClass(task.status)}">${statusText(task.status)}</span>
      </div>
      <div class="meta-line">${escapeHtml(task.task_type)} / ${escapeHtml(task.created_at)}</div>
      <div class="step">${escapeHtml(response.message || task.summary || "")}</div>
      ${
        artifacts.applied_files?.length
          ? `<div class="step">已写入：${artifacts.applied_files.map(escapeHtml).join("；")}</div>`
          : ""
      }
      ${artifacts.report ? `<div class="step">报告路径：${escapeHtml(artifacts.report)}</div>` : ""}
      ${
        verification.level
          ? `<div class="step">验证等级：${escapeHtml(verification.level)} / 已验证平台：${escapeHtml((verification.verified_platforms || []).join(", ") || "无")} / 未验证平台：${escapeHtml((verification.unverified_platforms || []).join(", ") || "无")}</div>`
          : ""
      }
      ${
        patchGuard
          ? `<div class="step">PatchGuard：${patchGuardStatusText(patchGuard.status)} / 人工确认：${
              humanReview?.patch_approved ? "是" : "否"
            }</div>`
          : ""
      }
      ${
        implementationPlan.status
          ? `<div class="agent-draft-summary">
              <strong>实现计划：${escapeHtml(planModeText)} / ${escapeHtml(statusText(implementationPlan.planning_status || implementationPlan.status))}</strong>
              <div class="step">${escapeHtml(implementationPlan.summary || "")}</div>
              ${planNodes.length ? `<div class="step">执行图覆盖：${resolvedPlanNodes} / ${planNodes.length}，置信度：${Math.round(Number(implementationPlan.confidence || 0) * 100)}%</div>` : ""}
              ${renderReadOnlyList(
                "证据缺口",
                openPlanGaps.map((item) => `${item.requirement_id || ""} · ${item.kind || ""} · ${item.message || ""}`),
                { compact: true },
              )}
              ${
                exploration.status
                  ? `<div class="step">探索状态：${escapeHtml(exploration.status)} / 候选假设：${escapeHtml(String((exploration.hypotheses || []).length))} / 已记录尝试：${escapeHtml(String((exploration.attempts || []).length))}</div>`
                  : ""
              }
              ${
                implementationPlan.generation_attempts
                  ? `<div class="step">受约束生成尝试：${escapeHtml(String(implementationPlan.generation_attempts))} 次</div>`
                  : ""
              }
              ${renderReadOnlyList("生成校验修复", implementationPlan.validation_feedback || [], { compact: true })}
              ${
                implementationPlan.generation_failure
                  ? `<div class="step">生成失败诊断：${escapeHtml(implementationPlan.generation_failure.code || "unknown")} / ${escapeHtml(implementationPlan.generation_failure.message || "")}</div>
                     ${renderReadOnlyList(
                       "分轮校验问题",
                       agentGenerationIssues(implementationPlan.generation_failure),
                       { compact: true },
                     )}`
                  : ""
              }
              ${renderReadOnlyList("参考实现", implementationPlan.reference_files || [], { compact: true })}
              ${renderReadOnlyList(
                "API 绑定",
                (implementationPlan.api_bindings || []).map((item) => `${item.symbol || ""} -> ${item.header || ""}`),
                { compact: true },
              )}
              ${renderReadOnlyList(
                implementationPlan.generation_path === "llm_synthesis" ? "参考覆盖缺口" : "阻塞原因",
                implementationPlan.reference_gaps || implementationPlan.blockers || [],
                { compact: true },
              )}
              ${renderReadOnlyList("入库门禁", implementationPlan.required_gates || [], { compact: true })}
            </div>`
          : ""
      }
      ${
        draft
          ? `<div class="agent-draft-summary">
              <strong>${escapeHtml(draft.name)}</strong>
              <div class="meta-line">${escapeHtml(draft.framework)} / ${escapeHtml(draft.suite)} / ${escapeHtml((draft.target_platforms || []).join(", "))}</div>
              <div class="step">RunTest: ${escapeHtml(draft.run_filter)}</div>
              <div class="step">地图：${escapeHtml(draft.map_name)}</div>
              ${
                implementation?.artifact_dir
                  ? `<div class="step">Unreal 产物目录：${escapeHtml(implementation.artifact_dir)}</div>`
                  : ""
              }
            </div>`
          : ""
      }
      ${
        validation
          ? `<div class="step">校验：${validation.passed ? "通过" : (validation.errors || []).map(escapeHtml).join("；")}</div>`
          : ""
      }
      <div class="tool-call-list">
        ${calls
          .map(
            (call) => `
              <div class="tool-call">
                <span class="status ${statusClass(call.status)}">${escapeHtml(statusText(call.status))}</span>
                <strong>${escapeHtml(agentToolNameText(call.tool_name))}</strong>
                <span>${escapeHtml(permissionText(call.permission))}</span>
              </div>
            `,
          )
          .join("")}
      </div>
      ${
        ["TESTSPEC_APPROVED", "EXPLORATION_REQUIRED", "PLAN_READY", "CAPABILITY_GAP", "IMPLEMENTATION_DRAFT", "IMPLEMENTATION_BLOCKED"].includes(task.status) ||
        (task.status === "FAILED" && Object.keys(task.result?.approved_testspec || {}).length)
          ? `<div class="button-row">
              <button class="primary-button" type="button" data-agent-action="regenerate-patch">继续生成测试代码</button>
              <button class="danger-button" type="button" data-agent-action="cancel-task">取消任务</button>
            </div>`
          : ""
      }
      ${generationTaskIsRunning(task.status) ? '<div class="button-row"><button class="danger-button" type="button" data-agent-action="cancel-task">取消后台任务</button></div>' : ""}
    </article>
  `;
}

function listToLines(value) {
  return Array.isArray(value) ? value.join("\n") : String(value || "");
}

function renderReviewTextarea(field, label, value, rows = 4) {
  return `
    <label>
      <span>${escapeHtml(label)}</span>
      <textarea data-testspec-field="${escapeHtml(field)}" rows="${Number(rows)}">${escapeHtml(listToLines(value))}</textarea>
    </label>
  `;
}

function renderReadOnlyList(label, values, options = {}) {
  const items = Array.isArray(values) ? values : [];
  const className = options.compact ? "review-readonly compact-list" : "review-readonly";
  return `
    <div class="${escapeHtml(className)}">
      <span>${escapeHtml(label)}</span>
      ${
        items.length
          ? `<ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
          : '<p class="step">暂无</p>'
      }
    </div>
  `;
}

function agentGenerationIssues(failure) {
  const attempts = Array.isArray(failure?.attempt_diagnostics) ? failure.attempt_diagnostics : [];
  const structured = attempts.flatMap((attempt) => {
    const issues = Array.isArray(attempt?.issues) ? attempt.issues : [];
    return issues.map((issue) => {
      const stage = issue?.stage ? ` · ${issue.stage}` : "";
      return `第 ${attempt.attempt || "?"} 次${stage}：${issue?.message || "未知校验错误"}`;
    });
  });
  return structured.length ? structured : failure?.validation_feedback || [];
}

function renderPlanningReview(task) {
  if (task.result?.testspec?.source_case_id) {
    return '<section class="agent-planning-panel wide-field"><p class="step">规格由已批准用例转换，保留需求来源、动作次数和断言检查点。实现阶段只选择执行方式与代码绑定。</p></section>';
  }
  const grounding = task.result?.grounding || {};
  const review = grounding.planning_review || {};
  const context = grounding.planner_context || {};
  const trace = task.result?.workflow_trace || [];
  const warnings = [...(review.blocking_issues || []), ...(review.warnings || [])];
  return `
    <section class="agent-planning-panel wide-field">
      <div class="review-readonly">
        <span>规划审查</span>
        <div class="agent-planning-grid">
          <div><strong>${escapeHtml(grounding.generation_mode || "unknown")}</strong><small>生成模式</small></div>
          <div><strong>${Math.round((review.coverage_score ?? 0) * 100)}%</strong><small>需求覆盖</small></div>
          <div><strong>${escapeHtml(String(context.similar_test_count ?? 0))}</strong><small>参考测试</small></div>
          <div><strong>${escapeHtml(String(context.source_count ?? 0))}</strong><small>源码符号</small></div>
          <div><strong>${escapeHtml(context.evidence_mode || "reference_and_source")}</strong><small>证据模式</small></div>
        </div>
        ${renderReadOnlyList("已覆盖需求", review.covered_requirements || [], { compact: true })}
        ${renderReadOnlyList("规划警告", warnings, { compact: true })}
      </div>
      <div class="review-readonly compact-list">
        <span>运行轨迹</span>
        ${
          trace.length
            ? `<ul>${trace.map((step) => `<li><strong>${escapeHtml(agentTraceNameText(step.name))}</strong>：${escapeHtml(step.summary)} <span class="status ${statusClass(step.status)}">${statusText(step.status)}</span></li>`).join("")}</ul>`
            : '<p class="step">暂无</p>'
        }
      </div>
    </section>
  `;
}

function renderTestSpecReview(task) {
  const spec = task.result?.testspec || {};
  const fromDesign = Boolean(spec.source_case_id);
  els.agentTaskDetail.innerHTML = `
    <article class="agent-review">
      <div class="panel-head compact">
        <div>
          <p class="section-kicker">人工审查</p>
          <h3>测试规格审查</h3>
        </div>
        <span class="status ${statusClass(task.status)}">${statusText(task.status)}</span>
      </div>
      <p class="step">原始需求：${escapeHtml(task.message)}</p>
      ${spec.source_case_id ? `<div class="review-readonly"><span>测试设计追溯</span><p><strong>${escapeHtml(spec.source_case_id)}</strong> · 设计版本 ${escapeHtml(String(spec.design_version || 1))} · Runner ${escapeHtml(spec.recommended_runner || "未指定")}</p><small>${escapeHtml((spec.requirement_refs || []).map((item) => item.block_id).join("、"))}</small></div>` : ""}
      ${renderPlanningReview(task)}
      <form id="testspecReviewForm" class="testspec-review-form" data-task-id="${escapeHtml(task.id)}">
        <label><span>测试名称</span><input data-testspec-field="test_name" value="${escapeHtml(spec.test_name)}" /></label>
        <label><span>测试类型</span><input data-testspec-field="test_type" value="${escapeHtml(spec.test_type || "CQTest")}" readonly /></label>
        <label><span>目标模块</span><input data-testspec-field="target_module" value="${escapeHtml(spec.target_module)}" readonly /></label>
        <label><span>执行方式</span><input data-testspec-field="execution_mode" value="${escapeHtml(spec.execution_mode || "编辑器自动化")}" readonly /></label>
        <label class="wide-field"><span>测试目标</span><textarea data-testspec-field="target_behavior" rows="3">${escapeHtml(spec.target_behavior)}</textarea></label>
        ${renderReviewTextarea("arrange", "准备步骤", spec.arrange)}
        ${renderReviewTextarea("act", "执行动作", spec.act, 3)}
        ${renderReviewTextarea("assert", "断言检查", spec.assert, 3)}
        ${renderReviewTextarea("source_dependencies", "相关 Lyra 类 / 组件", spec.source_dependencies)}
        ${renderReviewTextarea("risk", "风险点", spec.risk)}
        <label class="wide-field"><span>备注</span><textarea data-testspec-field="notes" rows="3">${escapeHtml(spec.notes || "")}</textarea></label>
        ${renderReadOnlyList("参考测试", spec.similar_tests)}
        ${renderReadOnlyList("相关源码文件", spec.related_source_files || spec.related_sources, { compact: true })}
        ${renderReadOnlyList("预计修改文件", spec.estimated_modified_files, { compact: true })}
        <label class="wide-field"><span>重新生成反馈</span><textarea id="testspecFeedbackInput" rows="2" placeholder="会同时带上当前已编辑的测试规格。例如：不要依赖真实武器资产，优先使用模拟武器或最小化测试对象。"></textarea></label>
        <div class="button-row three wide-field">
          <button class="primary-button" type="button" data-agent-action="approve-testspec">确认并生成测试代码</button>
          ${fromDesign ? '<span class="step">需求、步骤和断言来自已批准用例；修改请返回源用例。</span>' : '<button class="secondary-button" type="button" data-agent-action="regenerate-testspec">按当前修改重新生成</button>'}
          <button class="danger-button" type="button" data-agent-action="cancel-task">取消任务</button>
        </div>
      </form>
    </article>
  `;
  if (fromDesign) {
    els.agentTaskDetail.querySelectorAll('[data-testspec-field="target_behavior"], [data-testspec-field="arrange"], [data-testspec-field="act"], [data-testspec-field="assert"]').forEach((field) => { field.readOnly = true; });
  }
}

function renderPatchReview(task) {
  const result = task.result || {};
  const guard = result.patch_guard || {};
  const patch = result.patch || "";
  const canApprove = guard.status === "pass";
  els.agentTaskDetail.innerHTML = `
    <article class="agent-review">
      <div class="panel-head compact">
        <div>
          <p class="section-kicker">人工审查</p>
          <h3>代码补丁 / PatchGuard 审查</h3>
        </div>
        <span class="status ${statusClass(task.status)}">${statusText(task.status)}</span>
      </div>
      <div class="patchguard-summary ${canApprove ? "pass" : "fail"}">
        <strong>PatchGuard：${patchGuardStatusText(guard.status)}</strong>
        <span>越权修改：${guard.unauthorized_edit ? "是" : "否"} / 业务源码：${guard.business_source_modified ? "是" : "否"}</span>
      </div>
      ${renderReadOnlyList("修改文件", result.modified_files || guard.modified_files)}
      ${renderReadOnlyList("PatchGuard 警告", [...(guard.warnings || []), ...(guard.errors || [])])}
      <pre class="patch-diff"><code>${escapeHtml(patch)}</code></pre>
      <label class="wide-field"><span>重新生成反馈</span><textarea id="patchFeedbackInput" rows="2" placeholder="例如：减少依赖，改成更接近参考实现的断言方式。"></textarea></label>
      <div class="patch-execution-options">
        <label class="switch-row"><input id="agentExecuteBuildInput" type="checkbox" checked /><span>执行 UE 编译</span></label>
        <label class="switch-row"><input id="agentExecuteTestInput" type="checkbox" checked /><span>执行 UE Automation Test</span></label>
      </div>
      <div class="button-row three">
        <button class="primary-button" type="button" data-agent-action="approve-patch" ${canApprove ? "" : "disabled"}>确认写入并继续</button>
        <button class="secondary-button" type="button" data-agent-action="regenerate-patch">重新生成代码</button>
        <button class="danger-button" type="button" data-agent-action="cancel-task">取消任务</button>
      </div>
    </article>
  `;
}

function collectReviewedTestSpec() {
  const form = document.querySelector("#testspecReviewForm");
  const current = form.dataset.taskId ? lastAgentTask?.result?.testspec || {} : {};
  const spec = { ...current };
  form.querySelectorAll("[data-testspec-field]").forEach((field) => {
    const key = field.dataset.testspecField;
    const value = field.value.trim();
    if (["arrange", "act", "assert", "source_dependencies", "risk"].includes(key)) {
      spec[key] = value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    } else {
      spec[key] = value;
    }
  });
  spec.similar_tests = current.similar_tests || [];
  spec.related_source_files = current.related_source_files || current.related_sources || [];
  spec.estimated_modified_files = current.estimated_modified_files || [];
  return spec;
}

function renderAgentDrafts(drafts) {
  if (!drafts.length) {
    els.agentDraftList.innerHTML = '<p class="step">还没有已确认的生成草稿。</p>';
    return;
  }
  els.agentDraftList.innerHTML = drafts
    .map(
      (draft) => `
        <article class="case-card">
          <div class="panel-head compact">
            <div>
              <strong>${escapeHtml(draft.name)}</strong>
              <div class="meta-line">${escapeHtml(draft.framework)} / ${escapeHtml(draft.suite)}</div>
            </div>
            <span class="status ${statusClass(draft.status)}">${statusText(draft.status)}</span>
          </div>
          <p class="case-desc">${escapeHtml(draft.description)}</p>
          <div class="tag-row">
            ${(draft.tags || []).map((tag) => `<span class="target-pill">${escapeHtml(tag)}</span>`).join("")}
          </div>
          <div class="step">RunTest: ${escapeHtml(draft.run_filter)}</div>
          <div class="step">地图：${escapeHtml(draft.map_name)}</div>
          ${
            draft.validation?.unreal_implementation?.artifact_dir
              ? `<div class="step">Unreal 产物目录：${escapeHtml(draft.validation.unreal_implementation.artifact_dir)}</div>`
              : ""
          }
          <div class="step">风险：${escapeHtml((draft.risks || []).join("；") || "无")}</div>
          <div class="button-row single">
            <button class="secondary-button" type="button" data-promote-draft="${escapeHtml(draft.id)}" ${
              draft.status !== "ready" ? "disabled" : ""
            }>确认入库</button>
          </div>
        </article>
      `,
    )
    .join("");
}

async function loadAgentDrafts() {
  if (!els.agentDraftList) {
    return;
  }
  try {
    const drafts = await getJson("/api/agent/case-drafts?limit=20");
    renderAgentDrafts(drafts);
  } catch (error) {
    els.agentDraftList.innerHTML = `<p class="step">生成草稿加载失败：${escapeHtml(error.message)}</p>`;
  }
}

function readTestDesignLlmConfig() {
  const provider = els.testDesignProviderInput?.value || "qwen";
  const preset = AGENT_LLM_PROVIDER_PRESETS[provider] || AGENT_LLM_PROVIDER_PRESETS.qwen;
  const apiKey = els.testDesignApiKeyInput?.value.trim() || "";
  runtimeAgentApiKey = apiKey;
  return {
    provider,
    model: els.testDesignModelInput?.value.trim() || preset.model,
    base_url: els.testDesignBaseUrlInput?.value.trim() || preset.base_url,
    api_key: apiKey,
    ...(els.testDesignThinkingInput?.value ? { enable_thinking: els.testDesignThinkingInput.value === "true" } : {}),
  };
}

function applyTestDesignLlmConfig(config) {
  if (!els.testDesignForm) return;
  const provider = config.provider || "qwen";
  const preset = AGENT_LLM_PROVIDER_PRESETS[provider] || AGENT_LLM_PROVIDER_PRESETS.qwen;
  els.testDesignProviderInput.value = provider;
  els.testDesignModelInput.value = config.model || preset.model;
  els.testDesignBaseUrlInput.value = config.base_url || preset.base_url;
  if (els.testDesignThinkingInput) els.testDesignThinkingInput.value = config.enable_thinking == null ? "" : String(config.enable_thinking);
  if (runtimeAgentApiKey) els.testDesignApiKeyInput.value = runtimeAgentApiKey;
}

function renderTestDesignJob(job) {
  if (!job || !els.testDesignProgress) return;
  const progress = job.progress || {};
  const completed = Number(progress.completed || 0);
  const total = Number(progress.total || 9);
  const percent = job.status === "CASE_DESIGN_COMPLETED" ? 100 : Math.min(100, Math.round((completed / total) * 100));
  const checkpoints = job.checkpoints || [];
  const llmCalls = checkpoints.filter((item) => item.step_name?.startsWith("llm_call:"));
  const chargedTokens = llmCalls.reduce((sum, item) => sum + Number(item.payload?.charged_tokens || 0), 0);
  const tokenLimit = Number(job.generation_policy?.token_budget || 200000);
  const reviewIssues = job.result?.review?.issues || [];
  latestTestDesignReviewIssues = reviewIssues;
  const resolutions = job.result?.requirement_review?.resolutions || [];
  const gameDomain = job.result?.test_knowledge?.game_domain || {};
  const domainRules = gameDomain.rules || [];
  const domainWarnings = gameDomain.warnings || [];
  const automaticResolutions = resolutions.filter((item) => item.disposition?.startsWith("AUTO_RESOLVED") || item.disposition === "DISMISSED_LOW_VALUE");
  const staleRequirementReview = job.status === "WAITING_REQUIREMENT_CONFIRMATION" && !job.result?.semantic_requirement;
  els.testDesignJobStatus.textContent = `${statusText(job.status)} · ${percent}%`;
  els.testDesignProgress.innerHTML = `
    <article class="test-design-status-card">
      <div><span class="status ${statusClass(job.status)}">${escapeHtml(statusText(job.status))}</span><strong>${escapeHtml(job.summary || "")}</strong></div>
      <div class="test-design-progress-track"><i style="width:${percent}%"></i></div>
      <p>模型预算：${chargedTokens.toLocaleString()} / ${tokenLimit.toLocaleString()} token · ${llmCalls.length} 次调用</p>
      ${staleRequirementReview ? '<p class="agent-validation-errors">这是后端重启前生成的旧版需求审查记录，不会自动改写历史结果。请重新点击“生成测试用例”，新任务会使用语义推导和历史 TestIR 裁决。</p>' : ""}
      ${job.error ? `<p class="agent-validation-errors">${escapeHtml(job.error)}</p>` : ""}
      ${job.status === "PARTIAL_SUCCESS" ? `<button class="secondary-button compact-button" type="button" data-test-design-retry="${escapeHtml(job.id)}">重试失败 Unit / 审查</button>` : ""}
      ${Object.keys(job.result?.unit_failures || {}).length ? `<div class="agent-validation-errors"><strong>失败 Unit</strong><ul>${Object.entries(job.result.unit_failures).map(([unit, reason]) => `<li>${escapeHtml(unit)}：${escapeHtml(reason)}</li>`).join("")}</ul></div>` : ""}
      <ol class="test-design-checkpoints">${checkpoints.map((item) => `<li><b>${escapeHtml(item.step_name)}</b><span>${escapeHtml(item.status)}${item.step_name?.startsWith("llm_call:") ? ` · ${Number(item.payload?.charged_tokens || 0).toLocaleString()} token${item.payload?.error_category ? ` · ${escapeHtml(item.payload.error_category)}` : ""}` : ""}</span></li>`).join("")}</ol>
      ${automaticResolutions.length ? `<details class="test-design-artifact" open><summary>自动消解了 ${automaticResolutions.length} 个非产品问题</summary><ul>${automaticResolutions.map((item) => `<li><b>${escapeHtml(item.question_id)}</b> · ${escapeHtml(item.disposition)}：${escapeHtml(item.reason)}${item.evidence_refs?.length ? `<small>证据：${item.evidence_refs.map(escapeHtml).join("、")}</small>` : ""}</li>`).join("")}</ul></details>` : ""}
      ${domainRules.length || domainWarnings.length ? `<details class="test-design-artifact"><summary>玩法规则参考 · ${domainRules.length} 条</summary>${domainWarnings.map((warning) => `<p>${escapeHtml(warning)}</p>`).join("")}<ul>${domainRules.map((rule) => `<li><b>${escapeHtml(rule.title)}</b><p>${escapeHtml(rule.text)}</p><small>${escapeHtml(rule.source)} · 修订 ${escapeHtml(rule.revision)}</small></li>`).join("")}</ul></details>` : ""}
      ${reviewIssues.length ? `<div class="agent-validation-errors"><strong>独立 Reviewer：${reviewIssues.length} 个问题</strong><ul>${reviewIssues.map((issue) => `<li>${escapeHtml(issue.case_id || "全局")} · ${escapeHtml(issue.issue_type)}：${escapeHtml(issue.message)}</li>`).join("")}</ul></div>` : ""}
    </article>`;
  renderTestDesignConfirmations(job);
}

function renderTestDesignConfirmations(job) {
  if (!els.testDesignConfirmations) return;
  if (job.status === "WAITING_REQUIREMENT_CONFIRMATION" && !job.result?.semantic_requirement) {
    els.testDesignConfirmations.innerHTML = "";
    return;
  }
  const questions = (job.result?.requirement_review?.questions || []).filter((question) => question.blocking !== false);
  if (job.status !== "WAITING_REQUIREMENT_CONFIRMATION" || !questions.length) {
    els.testDesignConfirmations.innerHTML = "";
    return;
  }
  els.testDesignConfirmations.innerHTML = `
    <form id="testDesignConfirmationForm" class="test-design-confirmation-card">
      <div class="subsection-head"><strong>需求事实确认</strong><span>${questions.length} 个问题</span></div>
      ${questions.map((question) => `<label><span>${escapeHtml(question.question)}</span><small>${escapeHtml(question.reason || "该答案将作为人工确认事实写入新需求版本")}</small><textarea name="${escapeHtml(question.question_id)}" rows="2" required></textarea></label>`).join("")}
      <button class="primary-button" type="submit">提交确认并继续</button>
    </form>`;
}

async function loadTestDesignResults(jobId, job = null) {
  const [blocks, units, cases, coverage] = await Promise.all([
    getJson(`/api/test-design/jobs/${encodeURIComponent(jobId)}/blocks`),
    getJson(`/api/test-design/jobs/${encodeURIComponent(jobId)}/units`),
    getJson(`/api/test-design/jobs/${encodeURIComponent(jobId)}/cases`),
    getJson(`/api/test-design/jobs/${encodeURIComponent(jobId)}/coverage`),
  ]);
  latestTestDesignCases = cases;
  renderTestDesignResults(blocks, units, cases, coverage, job?.result?.review?.issues || []);
}

function renderTestDesignResults(blocks, units, caseRecords, coverage, reviewIssues = []) {
  if (!els.testDesignResults) return;
  const lus = units.filter((item) => item.unit_type === "LU");
  const ilus = units.filter((item) => item.unit_type === "ILU");
  const approved = caseRecords.filter((item) => item.case.review_status === "human_approved").length;
  const candidateCount = caseRecords.filter((item) => !["manual", "blocked"].includes(item.automation_decision?.decision)).length;
  const uncovered = coverage.uncovered_primary_block_ids || [];
  els.testDesignResults.innerHTML = `
    <section class="test-design-summary-grid">
      <article><span>BLOCK</span><strong>${blocks.length}</strong></article>
      <article><span>LU / ILU</span><strong>${lus.length} / ${ilus.length}</strong></article>
      <article><span>测试用例</span><strong>${caseRecords.length}</strong></article>
      <article><span>自动化候选</span><strong>${candidateCount}</strong></article>
      <article><span>已批准</span><strong>${approved}</strong></article>
    </section>
    <details class="test-design-artifact"><summary>BLOCK 原文与覆盖 <span class="status ${uncovered.length ? "failed" : "passed"}">${uncovered.length ? `缺 ${uncovered.length}` : "完整"}</span></summary>
      <div class="test-design-block-list">${blocks.map((block) => {
        const row = (coverage.blocks || []).find((item) => item.block_id === block.block_id) || {};
        return `<article><header><b>${escapeHtml(block.block_id)} · ${escapeHtml(block.title)}</b><span>${escapeHtml(row.role || "")}</span></header><p>${escapeHtml(block.text)}</p><small>行 ${Number(block.start_line)}-${Number(block.end_line)} · 用例 ${escapeHtml((row.case_ids || []).join("、") || "无")}</small></article>`;
      }).join("")}</div>
    </details>
    <details class="test-design-artifact"><summary>LU / ILU 结构</summary>
      <div class="test-design-unit-list">${units.map((unit) => `<article><span class="status ${unit.unit_type === "ILU" ? "running" : "ready"}">${escapeHtml(unit.unit_type)}</span><div><strong>${escapeHtml(unit.unit_id)} · ${escapeHtml(unit.title)}</strong><p>${escapeHtml(unit.summary || unit.flow_goal || "")}</p>${unit.handoffs ? `<small>${unit.handoffs.map((item) => `${escapeHtml(item.from_lu_id)} → ${escapeHtml(item.to_lu_id)}：${escapeHtml(item.artifact)}`).join("<br>")}</small>` : ""}</div></article>`).join("")}</div>
    </details>
    <section class="test-design-case-section">
      <div class="subsection-head"><strong>用例批量评审</strong><span>只有批准且路由为 CQTest 的用例可以进入代码生成</span></div>
      <div class="button-row"><button class="primary-button" type="button" data-test-design-batch="approve">批准选中</button><button class="secondary-button" type="button" data-test-design-batch="reject">拒绝选中</button></div>
      <div class="test-design-case-list">${caseRecords.map((record) => renderTestDesignCase(record, reviewIssues)).join("")}</div>
    </section>`;
}

function renderTestDesignCase(record, reviewIssues = []) {
  const value = record.case;
  const route = record.automation_decision || {};
  const canAutomate = value.review_status === "human_approved" && route.decision === "cqtest";
  const isApproved = value.review_status === "human_approved";
  const blockedReason = (route.missing_capabilities || []).length
    ? `缺少：${route.missing_capabilities.join("、")}`
    : (route.reason || `当前 Runner 为 ${route.decision || "未路由"}`);
  const nextAction = canAutomate
    ? `<button class="primary-button compact-button" type="button" data-create-design-automation="${escapeHtml(value.case_id)}">${record.automation_task_id ? "继续自动化实现" : "生成自动化实现"}</button>`
    : (isApproved ? `<button class="secondary-button compact-button" type="button" disabled title="${escapeHtml(blockedReason)}">暂不可进入自动化</button>` : "");
  const steps = value.steps || [];
  const issues = reviewIssues.filter((issue) => !issue.case_id || issue.case_id === value.case_id);
  return `<article class="test-design-case-card">
    <header><label><input type="checkbox" data-test-design-case-select value="${escapeHtml(value.case_id)}" /><span></span></label><div><strong>${escapeHtml(value.title)}</strong><small>${escapeHtml(value.case_id)} · ${escapeHtml(value.source_unit_id)}</small></div><span class="status ${statusClass(value.review_status)}">${escapeHtml(statusText(value.review_status))}</span></header>
    <p>${escapeHtml(value.objective)}</p>
    ${(value.domain_rule_evidence || []).length ? `<details><summary>本用例采用的玩法规则</summary><ul>${value.domain_rule_evidence.map((rule) => `<li>${escapeHtml(rule.text)}<small>${escapeHtml(rule.source)} · 修订 ${escapeHtml(rule.revision)}</small></li>`).join("")}</ul></details>` : ""}
    <ol>${steps.map((step) => `<li>${escapeHtml(step.action)}${step.expected?.length ? `<em> → ${escapeHtml(step.expected.join("；"))}</em>` : ""}</li>`).join("")}</ol>
    ${issues.length ? `<div class="agent-validation-errors"><strong>独立审查问题</strong><ul>${issues.map((issue) => `<li>${escapeHtml(issue.severity)} · ${escapeHtml(issue.issue_type)}：${escapeHtml(issue.message)}${issue.evidence_refs?.length ? `（${issue.evidence_refs.map(escapeHtml).join("、")}）` : ""}</li>`).join("")}</ul></div>` : ""}
    <footer><span>${escapeHtml(value.priority)} · ${escapeHtml(value.case_type)} · v${Number(value.version || 1)}</span><span>执行驱动候选：<b>${escapeHtml(route.decision || "未路由")}</b></span><button class="secondary-button compact-button" type="button" data-edit-design-case="${escapeHtml(value.case_id)}">修改用例</button>${nextAction}</footer>
    ${isApproved && !canAutomate ? `<small class="agent-validation-errors">${escapeHtml(blockedReason)}</small>` : ""}
  </article>`;
}

async function pollTestDesignJob(jobId) {
  if (testDesignPollTimer) clearTimeout(testDesignPollTimer);
  try {
    const job = await getJson(`/api/test-design/jobs/${encodeURIComponent(jobId)}`);
    if (jobId !== activeTestDesignJobId) return;
    renderTestDesignJob(job);
    const waiting = new Set(["WAITING_REQUIREMENT_CONFIRMATION", "WAITING_CASE_REVIEW", "PARTIAL_SUCCESS", "CASE_DESIGN_COMPLETED", "FAILED", "CANCELLED"]);
    if (["WAITING_CASE_REVIEW", "PARTIAL_SUCCESS", "CASE_DESIGN_COMPLETED", "FAILED"].includes(job.status)) {
      await loadTestDesignResults(jobId, job);
    }
    if (!waiting.has(job.status)) {
      testDesignPollTimer = setTimeout(() => pollTestDesignJob(jobId), 1000);
    } else {
      els.testDesignGenerateBtn.disabled = false;
      els.testDesignGenerateBtn.textContent = "生成测试用例";
    }
  } catch (error) {
    els.testDesignProgress.innerHTML = `<p class="agent-validation-errors">任务查询失败：${escapeHtml(error.message)}</p>`;
    els.testDesignGenerateBtn.disabled = false;
  }
}

async function loadLatestTestDesignJob() {
  if (!els.testDesignForm || activeTestDesignJobId) return;
  try {
    const jobs = await getJson("/api/test-design/jobs?limit=1");
    if (!jobs.length) return;
    activeTestDesignJobId = jobs[0].id;
    await pollTestDesignJob(activeTestDesignJobId);
  } catch (error) {
    els.testDesignProgress.innerHTML = `<p class="step">最近测试设计任务加载失败：${escapeHtml(error.message)}</p>`;
  }
}

const timelineActionTypes = ["move", "look", "button", "key", "ui_tap", "ui_swipe", "wait", "checkpoint"];

function timelineActionPayload(action) {
  const payload = { ...action };
  delete payload.at_ms;
  delete payload.type;
  Object.keys(payload).forEach((key) => payload[key] == null && delete payload[key]);
  return payload;
}

function renderTimelineRows() {
  if (!activeTimelineActions.length) {
    els.timelineRows.innerHTML = '<p class="step">时间轴为空。可以添加等待或检查点，也可以从原始事件重新编译。</p>';
    return;
  }
  els.timelineRows.innerHTML = activeTimelineActions
    .map(
      (action, index) => `
        <div class="timeline-row" data-timeline-index="${index}">
          <input data-timeline-at type="number" min="0" step="1" value="${Number(action.at_ms || 0)}" />
          <select data-timeline-type>
            ${timelineActionTypes.map((type) => `<option value="${type}" ${type === action.type ? "selected" : ""}>${type}</option>`).join("")}
          </select>
          <textarea data-timeline-payload>${escapeHtml(JSON.stringify(timelineActionPayload(action)))}</textarea>
          <button class="secondary-button" type="button" data-delete-timeline-action="${index}">删除</button>
        </div>
      `,
    )
    .join("");
}

function collectTimelineActions() {
  return Array.from(els.timelineRows.querySelectorAll("[data-timeline-index]")).map((row) => {
    const atMs = Number(row.querySelector("[data-timeline-at]").value);
    const type = row.querySelector("[data-timeline-type]").value;
    let payload = {};
    try {
      payload = JSON.parse(row.querySelector("[data-timeline-payload]").value || "{}");
    } catch (error) {
      throw new Error(`第 ${Number(row.dataset.timelineIndex) + 1} 行参数不是有效 JSON`);
    }
    return { at_ms: atMs, type, ...payload };
  });
}

async function openTimelineEditor(recordingId) {
  const recording = await getJson(`/api/recordings/${recordingId}`);
  activeTimelineRecordingId = recordingId;
  activeTimelineActions = recording.actions || [];
  els.timelineTitle.textContent = `${recording.name} · ${activeTimelineActions.length} 个动作`;
  const warnings = recording.conversion_warnings || [];
  els.timelineWarnings.innerHTML = warnings.length
    ? `<strong>${warnings.length} 个未转换事件</strong><br>${warnings.map(escapeHtml).join("<br>")}`
    : "全部原始事件均已转换。";
  renderTimelineRows();
  els.timelineEditor.hidden = false;
  els.timelineEditor.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderRecordings(recordings) {
  latestRecordings = recordings;
  if (els.performanceFaultRecording) {
    const previousRecording = els.performanceFaultRecording.value;
    const replayable = recordings
      .filter((recording) => recording.status === "saved" && Number(recording.action_count || 0) > 0)
      .slice()
      .reverse();
    els.performanceFaultRecording.innerHTML = replayable.length
      ? replayable.map((recording, index) => {
        const shortId = String(recording.id || "").slice(-8);
        const mapLabel = String(recording.map_name || "未指定地图").split("/").filter(Boolean).pop() || "未指定地图";
        return `<option value="${escapeHtml(recording.id)}">${index === 0 ? "最新 · " : ""}${escapeHtml(recording.name)} · ${escapeHtml(mapLabel)} · ${escapeHtml(recording.started_at || "")} · ${escapeHtml(shortId)}</option>`;
      }).join("")
      : '<option value="">没有可回放的录制用例</option>';
    if (replayable.some((recording) => recording.id === previousRecording)) {
      els.performanceFaultRecording.value = previousRecording;
    }
    updatePerformanceFaultReferenceOptions({ adoptClosest: true });
  }
  const active = recordings.find((recording) => recording.status === "recording");
  activeRecordingId = active ? active.id : "";
  els.stopRecordingBtn.disabled = !activeRecordingId;
  els.stopRecordingBtn.textContent = active && !active.game_recorder_ready ? "取消启动" : "停止并保存为用例";
  els.startRecordingBtn.disabled = Boolean(active);
  els.recordingState.textContent = active
    ? !active.game_recorder_ready
      ? "正在准备服务端、角色和游戏内录制器"
      : active.target_locked
        ? `录制中 / ${active.event_count} 个外部事件 / 游戏内视角已启用`
        : "游戏内录制已就绪 / 请让 Lyra 游戏窗口获得焦点"
    : "未开始";

  els.recordingCount.textContent = `${recordings.length} 条`;

  if (!recordings.length) {
    els.recordingSessions.innerHTML = '<p class="step">还没有录制任务。</p>';
    els.recordingCaseDetail.innerHTML = '<p class="step">完成一次录制后，可以在这里查看用例详情和执行相关操作。</p>';
    selectedRecordingId = "";
    return;
  }

  const orderedRecordings = recordings.slice().reverse();
  if (!orderedRecordings.some((recording) => recording.id === selectedRecordingId)) {
    selectedRecordingId = orderedRecordings.find((recording) => recording.status === "saved")?.id || orderedRecordings[0].id;
  }

  els.recordingSessions.innerHTML = orderedRecordings
    .map(
      (recording) => `
      <button class="recording-case-item ${recording.id === selectedRecordingId ? "active" : ""}" type="button" data-select-recording="${escapeHtml(recording.id)}">
        <span class="recording-case-item-head">
          <strong>${escapeHtml(recording.name)}</strong>
          <span class="status ${statusClass(recording.status)}">${escapeHtml(statusText(recording.status))}</span>
        </span>
        <span class="meta-line">${escapeHtml(recording.map_name || "未指定地图")}</span>
        <span class="step">${Number(recording.action_count ?? 0)} 个游戏动作 · ${escapeHtml(recording.started_at || "")}</span>
      </button>
    `,
    )
    .join("");

  const selected = orderedRecordings.find((recording) => recording.id === selectedRecordingId);
  const recordingType = selected.profile === "desktop_ui" ? "旧版坐标录制" : "Lyra 游戏内录制";
  const botCountLabel = selected.bot_count_source === "map_default"
    ? `地图默认（实际 ${selected.bot_count ?? "准备中"} 个）`
    : selected.bot_count_source === "explicit"
      ? `固定 ${selected.bot_count ?? selected.requested_bot_count ?? 0} 个`
      : selected.bot_count == null ? "旧录像未记录" : `${selected.bot_count} 个`;
  els.recordingCaseDetail.innerHTML = `
    <div class="panel-head compact">
      <div>
        <p class="section-kicker">Selected Case</p>
        <h3>${escapeHtml(selected.name)}</h3>
      </div>
      <span class="status ${statusClass(selected.status)}">${statusText(selected.status)}</span>
    </div>
    <p class="recording-detail-description">${escapeHtml(selected.description || "未填写用例描述。")}</p>
    <div class="recording-detail-grid">
      <div class="recording-detail-field"><span>启动地图</span><strong>${escapeHtml(selected.map_name || "未指定")}</strong></div>
      <div class="recording-detail-field"><span>录制方式</span><strong>${recordingType}</strong></div>
      <div class="recording-detail-field"><span>Bot 环境</span><strong>${escapeHtml(botCountLabel)}</strong></div>
      <div class="recording-detail-field"><span>游戏动作</span><strong>${Number(selected.action_count ?? 0)} 个</strong></div>
      <div class="recording-detail-field"><span>原始输入</span><strong>${Number(selected.event_count ?? 0)} 个</strong></div>
      <div class="recording-detail-field"><span>开始时间</span><strong>${escapeHtml(selected.started_at || "-")}</strong></div>
      <div class="recording-detail-field"><span>转换告警</span><strong>${Number(selected.warning_count ?? 0)} 个</strong></div>
    </div>
    ${selected.status === "saved" ? `<div class="button-row case-actions"><button class="secondary-button" type="button" data-edit-timeline="${escapeHtml(selected.id)}">编辑时间轴${selected.warning_count ? ` · ${Number(selected.warning_count)} 个告警` : ""}</button><button class="secondary-button" type="button" data-preflight-recording="${escapeHtml(selected.id)}" data-platform="windows">Windows 预检</button><button class="secondary-button" type="button" data-preflight-recording="${escapeHtml(selected.id)}" data-platform="android">Android 预检</button><button class="danger-button" type="button" data-delete-recording="${escapeHtml(selected.id)}" data-recording-name="${escapeHtml(selected.name)}">删除录制</button></div>` : '<p class="step">录制保存完成后，这里会显示时间轴、预检和删除操作。</p>'}
  `;
}

function renderSuites(nextSuites) {
  const selectedSuite = els.suiteSelect.value;
  suites = nextSuites;
  els.suiteSelect.innerHTML = suites.map((suite) => `<option value="${escapeHtml(suite.id)}">${escapeHtml(suite.name)}</option>`).join("");
  if (suites.some((suite) => suite.id === selectedSuite)) {
    els.suiteSelect.value = selectedSuite;
  } else if (suites.some((suite) => suite.id === "automation_platform_cqtest")) {
    els.suiteSelect.value = "automation_platform_cqtest";
  }
  renderSelectedSuite();
}

function renderTargets(nextTargets) {
  const selectedTarget = els.targetSelect.value;
  targets = nextTargets;
  els.targetSelect.innerHTML = targets
    .map((target) => {
      const suffix = target.build_exists ? "" : " / 未找到构建";
      return `<option value="${escapeHtml(target.id)}">${escapeHtml(target.name)}${suffix}</option>`;
    })
    .join("");
  if (els.buildGraphTargetSelect) {
    els.buildGraphTargetSelect.innerHTML = els.targetSelect.innerHTML;
  }
  if (targets.some((target) => target.id === selectedTarget)) {
    els.targetSelect.value = selectedTarget;
  }
  if (els.buildGraphTargetSelect && targets.some((target) => target.id === selectedTarget)) {
    els.buildGraphTargetSelect.value = selectedTarget;
  }
  renderSelectedTarget();
}

function renderSelectedSuite() {
  const suite = suites.find((item) => item.id === els.suiteSelect.value);
  if (!suite) {
    els.suiteDescription.textContent = "暂无自动化套件。";
    return;
  }
  els.runTestInput.value = suite.id === "automation_platform_cqtest" ? "Project" : suite.default_run_test;
  els.suiteDescription.innerHTML = `<strong>${escapeHtml(suite.name)}</strong><br />${escapeHtml(suite.description)}<br />${escapeHtml(suite.command_note)}`;
}

function renderSelectedTarget() {
  const target = targets.find((item) => item.id === els.targetSelect.value);
  if (!target) {
    return;
  }
  els.automationDeviceInput.value = target.kind === "android" ? deviceIdForPlatform("android") : deviceIdForPlatform(target.kind);
  const buildState = target.build_exists ? "构建已找到" : "构建未找到";
  els.suiteDescription.innerHTML += `<br /><br /><strong>${escapeHtml(target.name)}</strong><br />${escapeHtml(target.description)}<br />${escapeHtml(target.platform)} / ${escapeHtml(target.configuration)} / ${escapeHtml(buildState)}`;
}

function renderAutomationRuns(runs) {
  if (!runs.length) {
    els.automationRuns.innerHTML = '<p class="step">还没有自动化任务。</p>';
    return;
  }

  els.automationRuns.innerHTML = runs
    .slice()
    .reverse()
    .map(
      (run) => {
        const validation = run.validation || {};
        const validationLine = validation.message
          ? `<div class="step">过滤器校验：${escapeHtml(validation.status)} / ${escapeHtml(validation.message)}</div>`
          : "";
        const perfLine = run.performance_tool
          ? `<div class="step">性能采集：${escapeHtml(run.performance_tool)}${
              run.upload_dir ? ` / 上传目录：${escapeHtml(run.upload_dir)}` : ""
            }</div>`
          : "";
        const experiment = run.editor_experiment || {};
        const experimentLine = experiment.rhi
          ? `<div class="step">Editor Profile：${escapeHtml(experiment.rhi.toUpperCase())} / ${escapeHtml(experiment.scalability)} / ${escapeHtml(experiment.data_layer_set || "baseline")} / ${experiment.resolution_x}×${experiment.resolution_y} @ ${experiment.screen_percentage}% / 第 ${experiment.repeat_index} 次</div>`
          : "";
        const metrics = run.performance_summary || {};
        const metricsLine = Number(metrics.avg_frame_time_ms) > 0
          ? `<div class="step">采样结果：${Number(metrics.avg_fps || 0).toFixed(2)} FPS / ${Number(metrics.avg_frame_time_ms).toFixed(2)} ms / P95 ${Number(metrics.p95_frame_time_ms || 0).toFixed(2)} ms</div>`
          : metrics.unavailable_reason
            ? `<div class="step">采样结果：${escapeHtml(metrics.unavailable_reason)}</div>`
            : "";
        const comparison = run.editor_comparison || {};
        const delta = comparison.delta_percent || {};
        const comparisonLine = comparison.variant_id
          ? comparison.is_control
            ? `<div class="step"><strong>Control 变体</strong> · ${comparison.sample_runs || 0} 次有效重复</div>`
            : `<div class="step"><strong>相对 Control</strong> · FPS ${Number(delta.avg_fps || 0).toFixed(2)}% / Frame ${Number(delta.avg_frame_time_ms || 0).toFixed(2)}% / GPU ${Number(delta.avg_gpu_time_ms || 0).toFixed(2)}% / P95 ${Number(delta.p95_frame_time_ms || 0).toFixed(2)}% · ${comparison.sample_runs || 0} 次有效重复</div>`
          : "";
        return `
      <article class="run">
        <div class="panel-head compact">
          <strong>${escapeHtml(run.suite_name)}</strong>
          <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
        </div>
        <div class="meta-line">${escapeHtml(run.kind)} / ${escapeHtml(run.target_name)} / ${escapeHtml(displayDeviceId(run))}</div>
        <pre class="command">${escapeHtml(run.command)}</pre>
        ${validationLine}
        ${experimentLine}
        ${perfLine}
        ${metricsLine}
        ${comparisonLine}
        ${renderTraceActions(run.trace_files || [])}
        <div class="step">报告路径：${escapeHtml(run.report_path)}</div>
      </article>
    `;
      },
    )
    .join("");
}

const SCENE_LAYER_MAP = "/ShooterCore/Maps/L_ShooterPerf_ThreeLayer";
const SCENE_LAYER_VARIANTS = [
  { id: "full", label: "全量场景", shortLabel: "全量", layers: "Base + Cubes + FX", states: ["activated", "activated", "activated"] },
  { id: "without_fx", label: "关闭特效", shortLabel: "无特效", layers: "Base + Cubes", states: ["activated", "activated", "unloaded"] },
  { id: "base_only", label: "基础场景", shortLabel: "基础", layers: "Base", states: ["activated", "unloaded", "unloaded"] },
];
const SCENE_LAYER_METRICS = [
  { key: "avg_fps", label: "平均 FPS", unit: "FPS", higherBetter: true },
  { key: "avg_frame_time_ms", label: "平均帧时间", unit: "ms" },
  { key: "p95_frame_time_ms", label: "P95 帧时间", unit: "ms" },
  { key: "avg_game_thread_time_ms", label: "Game Thread", unit: "ms" },
  { key: "avg_render_thread_time_ms", label: "Render Thread", unit: "ms" },
  { key: "avg_gpu_time_ms", label: "GPU 时间", unit: "ms" },
  { key: "memory_peak_mb", label: "内存峰值", unit: "MB" },
  { key: "hitch_count", label: "Hitch 数量", unit: "次" },
];

function medianNumber(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function sceneLayerVariantMetrics(runs, variantId) {
  const variantRuns = runs.filter((run) => run.performance_summary?.scene_layer_experiment?.variant === variantId);
  const metrics = {};
  SCENE_LAYER_METRICS.forEach(({ key }) => {
    const value = medianNumber(variantRuns.map((run) => Number(run.performance_summary?.[key])).filter(Number.isFinite));
    if (value !== null) metrics[key] = value;
  });
  return metrics;
}

function mountSceneLayerMetricChart(container, metric, values) {
  if (!container) return;
  const finiteValues = values.map((value) => Number(value)).filter(Number.isFinite);
  if (!finiteValues.length) return;
  const width = 360;
  const height = 210;
  const baseline = 158;
  const maxValue = Math.max(...finiteValues, 0.0001);
  const svg = makeSvg("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": `${metric.label}三层对比`,
    class: "scene-layer-chart-svg",
  });
  svg.appendChild(makeSvg("line", { x1: 18, y1: baseline, x2: 342, y2: baseline, class: "scene-chart-axis" }));
  values.forEach((rawValue, index) => {
    const value = Number(rawValue);
    const x = 42 + index * 108;
    const barHeight = Number.isFinite(value) ? Math.max(3, (Math.max(0, value) / maxValue) * 112) : 0;
    const bar = makeSvg("rect", {
      x,
      y: baseline - barHeight,
      width: 58,
      height: barHeight,
      rx: 6,
      class: `scene-chart-bar scene-chart-bar-${index + 1}`,
    });
    svg.appendChild(bar);
    const valueLabel = makeSvg("text", { x: x + 29, y: baseline - barHeight - 8, class: "scene-chart-value", "text-anchor": "middle" });
    valueLabel.textContent = Number.isFinite(value) ? value.toFixed(metric.key === "hitch_count" ? 0 : 2) : "—";
    svg.appendChild(valueLabel);
    const stageLabel = makeSvg("text", { x: x + 29, y: 184, class: "scene-chart-label", "text-anchor": "middle" });
    stageLabel.textContent = SCENE_LAYER_VARIANTS[index].shortLabel;
    svg.appendChild(stageLabel);
  });
  container.appendChild(svg);
}

function renderSceneLayerResults(runs) {
  if (!els.sceneLayerResult || !els.sceneLayerProgress) return;
  const candidateRuns = (runs || []).filter((run) => {
    const experiment = run.performance_summary?.scene_layer_experiment || {};
    const layerNames = (experiment.data_layers || []).map((layer) => layer.name);
    return run.target_platform === "windows_client"
      && SCENE_LAYER_VARIANTS.some((variant) => variant.id === experiment.variant)
      && ["DL_Perf_Base", "DL_Perf_Cubes", "DL_Perf_FX"].every((name) => layerNames.includes(name));
  });
  const grouped = new Map();
  candidateRuns.forEach((run) => {
    const matrixId = run.performance_summary?.scene_layer_experiment?.matrix_id;
    if (matrixId) grouped.set(matrixId, [...(grouped.get(matrixId) || []), run]);
  });
  if (!grouped.has(activeSceneLayerMatrixId) && grouped.size) {
    activeSceneLayerMatrixId = [...grouped.entries()]
      .sort(([, left], [, right]) => String(right[0]?.created_at || "").localeCompare(String(left[0]?.created_at || "")))[0][0];
    localStorage.setItem("lyra.sceneLayerMatrixId", activeSceneLayerMatrixId);
  }
  const matrixRuns = grouped.get(activeSceneLayerMatrixId) || [];
  if (!matrixRuns.length) {
    els.sceneLayerProgress.textContent = "尚未运行";
    els.sceneLayerResult.innerHTML = '<div class="empty-state"><strong>等待分层测试</strong><span>点击“开始三个分层测试”后，这里会显示执行进度和最终对比。</span></div>';
    return;
  }

  const terminalStatuses = new Set(["passed", "failed", "canceled", "dry_run"]);
  const finishedCount = matrixRuns.filter((run) => terminalStatuses.has(run.status)).length;
  const passedCount = matrixRuns.filter((run) => run.status === "passed").length;
  const allFinished = matrixRuns.length >= 3 && matrixRuns.every((run) => terminalStatuses.has(run.status));
  els.sceneLayerProgress.textContent = allFinished ? `${passedCount} / 3 通过` : `${finishedCount} / 3 完成`;

  const stageStatus = SCENE_LAYER_VARIANTS.map((variant) => {
    const run = matrixRuns.find((item) => item.performance_summary?.scene_layer_experiment?.variant === variant.id);
    return `<article><div><strong>${variant.label}</strong><span>${variant.layers}</span></div><span class="status ${statusClass(run?.status)}">${run ? statusText(run.status) : "等待"}</span></article>`;
  }).join("");
  if (!allFinished) {
    els.sceneLayerResult.innerHTML = `<div class="scene-layer-run-progress">${stageStatus}</div><div class="scene-layer-wait"><strong>正在等待三个 Client 回放结束</strong><span>动作窗口的 Unreal Insights 数据解析完成后自动绘图。</span></div>`;
    return;
  }

  const metricsByVariant = Object.fromEntries(SCENE_LAYER_VARIANTS.map((variant) => [variant.id, sceneLayerVariantMetrics(matrixRuns, variant.id)]));
  const availableMetrics = SCENE_LAYER_METRICS.filter((metric) => SCENE_LAYER_VARIANTS.some((variant) => Number.isFinite(Number(metricsByVariant[variant.id]?.[metric.key]))));
  if (!availableMetrics.length) {
    els.sceneLayerResult.innerHTML = `<div class="scene-layer-run-progress">${stageStatus}</div><div class="empty-state"><strong>测试已结束，但没有可绘制的性能数据</strong><span>请检查回放动作窗口的 Unreal Insights 产物和运行详情。</span></div>`;
    return;
  }

  const impactRows = availableMetrics.map((metric) => {
    const full = Number(metricsByVariant.full?.[metric.key]);
    const withoutFx = Number(metricsByVariant.without_fx?.[metric.key]);
    const base = Number(metricsByVariant.base_only?.[metric.key]);
    const fxImpact = metric.higherBetter ? withoutFx - full : full - withoutFx;
    const cubeImpact = metric.higherBetter ? base - withoutFx : withoutFx - base;
    const formatImpact = (value) => Number.isFinite(value) ? `${value >= 0 ? "+" : ""}${value.toFixed(metric.key === "hitch_count" ? 0 : 2)} ${metric.unit}` : "—";
    return `<tr><th>${metric.label}</th><td>${formatImpact(fxImpact)}</td><td>${formatImpact(cubeImpact)}</td></tr>`;
  }).join("");

  els.sceneLayerResult.innerHTML = `
    <div class="scene-layer-run-progress">${stageStatus}</div>
    <div class="scene-layer-chart-grid">
      ${availableMetrics.map((metric) => `<article class="scene-layer-chart-card"><header><strong>${metric.label}</strong><span>${metric.unit}</span></header><div data-scene-layer-chart="${metric.key}"></div></article>`).join("")}
    </div>
    <section class="scene-layer-impact"><div class="subsection-head"><strong>相邻图层性能贡献</strong><span>正值表示关闭该层后性能改善或资源下降</span></div><div class="scene-layer-table-wrap"><table><thead><tr><th>关键指标</th><th>FX 层影响</th><th>Cube 层影响</th></tr></thead><tbody>${impactRows}</tbody></table></div></section>`;
  availableMetrics.forEach((metric) => {
    const values = SCENE_LAYER_VARIANTS.map((variant) => metricsByVariant[variant.id]?.[metric.key]);
    mountSceneLayerMetricChart(els.sceneLayerResult.querySelector(`[data-scene-layer-chart="${metric.key}"]`), metric, values);
  });
}

function renderBuildGraphRuns(runs) {
  if (!els.buildGraphRuns) {
    return;
  }
  if (!runs.length) {
    els.buildGraphRuns.innerHTML = '<p class="step">还没有 BuildGraph 任务。</p>';
    return;
  }

  els.buildGraphRuns.innerHTML = runs
    .slice()
    .reverse()
    .map(
      (run) => `
      <article class="run">
        <div class="panel-head compact">
          <strong>BuildGraph / ${escapeHtml(run.target_name)}</strong>
          <span class="status ${statusClass(run.status)}">${escapeHtml(statusText(run.status))}</span>
        </div>
        <div class="meta-line">${escapeHtml(run.device_id)} / ${escapeHtml(run.created_at)}</div>
        <pre class="command">${escapeHtml(run.command)}</pre>
        <div class="step">XML：${escapeHtml(run.script_path)}</div>
      </article>
    `,
    )
    .join("");
}

function renderCiData(pipelinePayload, plans, leases, summary) {
  const pipelines = pipelinePayload?.items || [];
  latestCiPipelines = pipelines;
  els.ciPipelineCount.textContent = summary?.total ?? pipelinePayload?.total ?? pipelines.length;
  els.ciPassedCount.textContent = summary?.passed ?? pipelines.filter((item) => item.status === "passed").length;
  els.ciFailedCount.textContent = summary?.failed ?? pipelines.filter((item) => item.status === "failed").length;
  els.ciLeaseCount.textContent = summary?.device_leases ?? leases.length;

  if (!pipelines.length) {
    els.ciPipelineList.innerHTML = '<p class="step">还没有 CI 流水线。可通过 Jenkins 或 CI API 创建。</p>';
    els.ciPipelineDetail.innerHTML = '<p class="step">流水线创建后，这里会展示阶段时间线。</p>';
  } else {
    if (!activeCiPipelineId || !pipelines.some((item) => item.id === activeCiPipelineId)) {
      activeCiPipelineId = pipelines[0].id;
    }
    els.ciPipelineList.innerHTML = pipelines
      .map(
        (pipeline) => `
          <button class="ci-pipeline-card ${pipeline.id === activeCiPipelineId ? "active" : ""}"
                  type="button" data-ci-pipeline-id="${escapeHtml(pipeline.id)}">
            <span>
              <strong>${escapeHtml(pipeline.external_id)}</strong>
              <small>${escapeHtml(pipeline.provider)} / ${escapeHtml(pipeline.branch || "未指定分支")}</small>
            </span>
            <span class="status ${statusClass(pipeline.status)}">${statusText(pipeline.status)}</span>
          </button>
        `,
      )
      .join("");
    renderCiPipelineDetail(pipelines.find((item) => item.id === activeCiPipelineId));
  }

  if (!plans.length) {
    els.ciPlanList.innerHTML = '<p class="step">还没有可复用测试计划，可通过 /api/ci/test-plans 创建。</p>';
  } else {
    const selectedPlan = els.ciTestPlanSelect.value;
    els.ciTestPlanSelect.innerHTML = plans
      .map((plan) => `<option value="${escapeHtml(plan.id)}">${escapeHtml(plan.name)}</option>`)
      .join("");
    if (plans.some((plan) => plan.id === selectedPlan)) {
      els.ciTestPlanSelect.value = selectedPlan;
    }
    els.ciPlanList.innerHTML = plans
      .map((plan) => {
        const gate = plan.quality_gate || {};
        return `
          <article class="run">
            <div class="panel-head compact">
              <strong>${escapeHtml(plan.name)}</strong>
              <span class="soft-label">${plan.case_ids.length} 个用例</span>
            </div>
            <div class="meta-line">${escapeHtml(plan.id)}</div>
            <p class="step">${escapeHtml(plan.description || "暂无说明")}</p>
            <div class="step">门禁：失败 ≤ ${Number(gate.max_failed_cases ?? 0)} / 最低通过率 ${Number(gate.minimum_pass_rate ?? 100)}%</div>
          </article>
        `;
      })
      .join("");
  }
}

function renderCiPipelineDetail(pipeline) {
  if (!pipeline) return;
  const artifact = pipeline.artifact || {};
  const gate = pipeline.gate_result || {};
  const stages = pipeline.stages || [];
  const canCancel = ["queued", "running"].includes(pipeline.status);
  const canRetry = ["passed", "failed", "canceled"].includes(pipeline.status) && pipeline.execute_requested;
  els.ciPipelineDetail.innerHTML = `
    <div class="panel-head compact">
      <div>
        <p class="section-kicker">${escapeHtml(pipeline.provider)}</p>
        <h3>${escapeHtml(pipeline.external_id)}</h3>
      </div>
      <span class="status ${statusClass(pipeline.status)}">${statusText(pipeline.status)}</span>
    </div>
    <div class="ci-detail-meta">
      <span>仓库：${escapeHtml(pipeline.repository || "-")}</span>
      <span>分支：${escapeHtml(pipeline.branch || "-")}</span>
      <span>Commit：${escapeHtml((pipeline.commit_sha || "-").slice(0, 12))}</span>
      <span>设备：${escapeHtml(pipeline.device_id)}</span>
      <span>APK：${escapeHtml(shortPath(artifact.path) || "未提供")}</span>
      <span>部署：${statusText(pipeline.deployment_status)}</span>
    </div>
    <div class="ci-stage-list">
      ${stages
        .map(
          (stage) => `
            <article class="ci-stage">
              <span class="ci-stage-dot ${statusClass(stage.status)}"></span>
              <div>
                <strong>${escapeHtml(stage.display_name)}</strong>
                <p>${escapeHtml(stage.summary || statusText(stage.status))}</p>
              </div>
              <span class="status ${statusClass(stage.status)}">${statusText(stage.status)}</span>
            </article>
          `,
        )
        .join("")}
    </div>
    <div class="feature-note">
      <strong>质量结论</strong>
      <p>${escapeHtml(gate.summary || pipeline.summary)}</p>
      ${gate.total != null ? `<p>通过 ${Number(gate.passed_cases)} / 失败 ${Number(gate.failed_cases)} / 跳过 ${Number(gate.skipped_cases)} / 通过率 ${Number(gate.pass_rate)}%</p>` : ""}
    </div>
    <div class="button-row">
      <a class="secondary-button" href="${API_ORIGIN}/api/ci/pipelines/${encodeURIComponent(pipeline.id)}/junit.xml" target="_blank">JUnit 报告</a>
      ${canCancel ? `<button class="secondary-button" type="button" data-cancel-ci="${escapeHtml(pipeline.id)}">取消流水线</button>` : ""}
      ${canRetry ? `<button class="secondary-button" type="button" data-retry-ci="${escapeHtml(pipeline.id)}">重新执行</button>` : ""}
    </div>
  `;
}

async function cancelCiPipeline(pipelineId) {
  await getJson(`/api/ci/pipelines/${encodeURIComponent(pipelineId)}/cancel`, { method: "POST" });
  await refresh();
}

async function retryCiPipeline(pipelineId) {
  const pipeline = await getJson(`/api/ci/pipelines/${encodeURIComponent(pipelineId)}/retry`, { method: "POST" });
  activeCiPipelineId = pipeline.id;
  await refresh();
}

async function createCiPipelineFromForm() {
  const form = new FormData(els.ciTriggerForm);
  const execute = form.get("execute") === "on";
  const deployArtifact = form.get("deploy_artifact") === "on";
  const artifactPath = String(form.get("artifact_path") || "").trim();
  const payload = {
    provider: "manual",
    external_id: String(form.get("external_id") || "").trim() || `manual-${Date.now()}`,
    test_plan: String(form.get("test_plan") || "android-smoke"),
    case_ids: [],
    device_id: String(form.get("device_id") || "demo-device-001").trim(),
    performance_tool: "csv_profiler",
    install_policy: deployArtifact ? "replace" : "never",
    deploy_artifact: deployArtifact,
    execute,
  };
  if (artifactPath) {
    payload.artifact = { path: artifactPath };
  }
  els.ciTriggerResult.textContent = "正在创建流水线...";
  const pipeline = await getJson("/api/ci/pipelines", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  activeCiPipelineId = pipeline.id;
  els.ciTriggerResult.textContent = `已创建：${pipeline.external_id} / ${statusText(pipeline.status)}`;
  els.ciTriggerForm.elements.external_id.value = "";
  await refresh();
}

let chaosFaultTypes = {
  latency: { label: "固定延迟", category: "network", provider: "UE NetDriver", field: "latency_ms", strengthLabel: "延迟", unit: "ms", value: 150, max: 5000 },
  jitter: { label: "网络抖动", category: "network", provider: "UE NetDriver", field: "jitter_ms", strengthLabel: "抖动范围", unit: "ms", value: 80, max: 2000 },
  packet_loss: { label: "随机丢包", category: "network", provider: "UE NetDriver", field: "packet_loss_percent", strengthLabel: "丢包率", unit: "%", value: 10, max: 95 },
  disconnect: { label: "网络黑洞", category: "network", provider: "UE NetDriver", field: null, strengthLabel: "", unit: "", value: null, max: null },
  bandwidth_limit: { label: "带宽限制", category: "network", provider: "UDP Fault Gateway", field: "bandwidth_kbps", strengthLabel: "带宽上限", unit: "Kbps", value: 256, max: 10000000 },
  game_thread_cpu: { label: "Game Thread CPU", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "每帧忙等", unit: "ms", value: 8, max: 20, patterns: ["sustained", "burst", "ramp"] },
  render_thread_cpu: { label: "Render Thread CPU", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "每帧忙等", unit: "ms", value: 5, max: 10, patterns: ["sustained", "burst", "ramp"] },
  gpu: { label: "GPU 渲染压力", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "屏幕百分比", unit: "%", value: 150, max: 200, patterns: ["sustained", "ramp"] },
  memory_retention: { label: "内存驻留", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "驻留内存", unit: "MB", value: 64, max: 128, patterns: ["sustained", "step", "growth", "recover", "ramp"] },
  memory_churn: { label: "内存分配/释放抖动", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "每帧分配量", unit: "MB/frame", value: 8, max: 32, patterns: ["sustained", "burst"] },
  memory_bandwidth: { label: "内存读写带宽", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "逻辑读写预算", unit: "MiB/s", value: 256, max: 4096, patterns: ["sustained", "burst", "ramp"] },
  disk_io: { label: "同步磁盘 I/O", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "每秒读写量", unit: "MB/s", value: 4, max: 16, patterns: ["sustained", "burst", "ramp"] },
  synchronous_asset_load: { label: "同步资源冷加载", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "执行次数", unit: "次", value: 1, max: 1, patterns: ["sustained"], requiresAsset: true, mustBeFirst: true },
  forced_gc: { label: "UE 强制垃圾回收", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "执行次数", unit: "次", value: 1, max: 5, patterns: ["sustained"] },
  game_thread_hitch: { label: "Game Thread 瞬时卡顿", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "单次卡顿", unit: "ms", value: 120, max: 500, patterns: ["sustained", "burst"] },
  world_time_dilation: { label: "世界时间缩放", category: "ue", provider: "LyraTestAgent", field: "intensity", strengthLabel: "时间倍率", unit: "x", value: 0.25, min: 0.05, max: 1, step: 0.05, patterns: ["sustained"] },
};

let chaosFaultGroups = [
  { key: "network", label: "网络链路", types: ["latency", "jitter", "packet_loss", "disconnect", "bandwidth_limit"] },
  { key: "resource", label: "资源压力", types: ["game_thread_cpu", "render_thread_cpu", "gpu", "memory_retention", "memory_churn", "memory_bandwidth", "disk_io"] },
  { key: "ue_internal", label: "UE 内部", types: ["game_thread_hitch", "world_time_dilation", "forced_gc", "synchronous_asset_load"] },
];

function chaosFaultGroup(type) {
  return chaosFaultTypes[type]?.group || chaosFaultGroups.find((group) => group.types.includes(type))?.key || "resource";
}

function applyChaosFaultCatalog(catalog) {
  if (!catalog || catalog.schema_version !== 1 || !Array.isArray(catalog.fault_types)) return;
  const nextTypes = {};
  catalog.fault_types.forEach((item) => {
    if (!item?.type || !item?.label || !item?.category) return;
    nextTypes[item.type] = {
      label: item.label,
      category: item.category,
      provider: item.provider,
      field: item.field,
      strengthLabel: item.strength_label,
      unit: item.unit,
      value: item.default,
      min: item.minimum,
      max: item.maximum,
      step: item.step || 1,
      maxDurationSeconds: item.max_duration_seconds,
      patterns: item.patterns || [],
      requiresAsset: Boolean(item.requires_asset),
      mustBeFirst: Boolean(item.must_be_first),
      group: item.group,
      supportedRoleKinds: item.supported_role_kinds || [],
      directions: item.directions || [],
      evidence: item.evidence || [],
    };
  });
  if (Array.isArray(catalog.groups) && catalog.groups.length) chaosFaultGroups = catalog.groups;
  if (Object.keys(nextTypes).length) chaosFaultTypes = nextTypes;
}

let chaosFaultChain = [{
  type: "packet_loss",
  direction: "bidirectional",
  duration_seconds: 5,
  recovery_seconds: 10,
  packet_loss_percent: 10,
  max_position_error_2d: 150,
}];
let chaosSemanticTimeline = null;
let chaosAnchorActionIndex = 0;
let chaosActionCategory = "combat";

function createChaosFault(type = "latency") {
  const config = chaosFaultTypes[type];
  const fault = {
    type,
    direction: "bidirectional",
    duration_seconds: 5,
    recovery_seconds: 10,
    max_position_error_2d: 150,
    target_role_id: defaultChaosClientRole(),
    pattern: config.patterns?.[0] || "sustained",
    asset_path: "",
  };
  if (config.field) fault[config.field] = config.value;
  const workload = defaultFaultWorkload(type);
  if (workload) { fault.workload = workload; fault.workload_version = ["memory_retention", "memory_churn"].includes(type) ? 3 : 2; }
  return fault;
}

function defaultFaultWorkload(type) {
  if (!["memory_retention", "memory_churn", "memory_bandwidth", "disk_io"].includes(type)) return null;
  return {
    execution_thread: "worker",
    ...(type === "memory_churn" ? { target_allocations_per_sec: 1000, max_mib_per_sec: 64 } : {}),
    ...(type === "memory_retention" ? { ramp_up_seconds: 1, hold_seconds: 3, ramp_down_seconds: 1 } : {}),
    min_block_bytes: 64, max_block_bytes: 1048576,
    min_lifetime_ms: 20, max_lifetime_ms: 1000, max_live_blocks: 1024,
    max_live_mib: type === "memory_retention" ? 128 : 64,
    touch_pages: false, buffer_mib: 16, chunk_bytes: 262144,
  };
}

function renderFaultWorkloadFields(type, workload) {
  if (!workload) return "";
  const numeric = (field, label, min, max, fallback) => `<label><span>${label}</span><input type="number" min="${min}" max="${max}" step="any" data-workload-field="${field}" value="${workload[field] ?? fallback ?? ""}" /></label>`;
  const thread = `<label><span>执行线程</span><select data-workload-field="execution_thread"><option value="worker" ${workload.execution_thread === "worker" ? "selected" : ""}>后台 Worker</option><option value="game_thread" ${workload.execution_thread === "game_thread" ? "selected" : ""}>Game Thread</option></select></label>`;
  if (type === "memory_retention") return thread
    + numeric("ramp_up_seconds", "增长阶段（秒）", 0, 30, 1)
    + numeric("hold_seconds", "保持阶段（秒）", 0, 30, 3)
    + numeric("ramp_down_seconds", "释放阶段（秒）", 0, 30, 1)
    + numeric("max_live_mib", "占用上限（MiB）", 1, 128, 128);
  if (type === "memory_churn") return thread
    + numeric("target_allocations_per_sec", "目标申请次数 / 秒", 1, 10000, workload.allocation_rate_per_second ?? 1000)
    + numeric("max_mib_per_sec", "申请量上限（MiB/s）", 0.001, 512, workload.allocation_mib_per_second ?? 64)
    + numeric("min_block_bytes", "最小块（字节）", 64, 1048576, 64)
    + numeric("max_block_bytes", "最大块（字节）", 64, 1048576, 1048576)
    + numeric("min_lifetime_ms", "最短存活（ms）", 1, 30000, 20)
    + numeric("max_lifetime_ms", "最长存活（ms）", 1, 30000, 1000)
    + numeric("max_live_blocks", "存活块上限", 1, 4096, 1024)
    + numeric("max_live_mib", "存活容量上限（MiB）", 1, 128, 64)
    + `<label><span>申请后逐页写入</span><input type="checkbox" data-workload-field="touch_pages" ${workload.touch_pages ? "checked" : ""} /></label>`;
  return thread + (type === "memory_bandwidth" ? numeric("buffer_mib", "每块缓冲区（MiB，共两块）", 1, 64, 16) : "")
    + numeric("chunk_bytes", "每批处理（字节）", 64, 1048576, 262144);
}

function readFaultWorkloadFields(container, type, seed) {
  const workload = defaultFaultWorkload(type);
  if (!workload) return null;
  container?.querySelectorAll("[data-workload-field]").forEach((field) => {
    if (field.value === "" && field.type !== "checkbox") {
      if (["ramp_up_seconds", "hold_seconds", "ramp_down_seconds"].includes(field.dataset.workloadField)) workload[field.dataset.workloadField] = null;
      return;
    }
    workload[field.dataset.workloadField] = field.type === "checkbox" ? field.checked
      : field.dataset.workloadField === "execution_thread" ? field.value : Number(field.value);
    if (field.dataset.workloadField === "allocation_rate_per_second") workload.target_allocations_per_sec = Number(field.value);
    if (field.dataset.workloadField === "allocation_mib_per_second") workload.max_mib_per_sec = Number(field.value);
  });
  workload.seed = seed;
  return workload;
}

function formatFaultWorkloadEvidence(evidence) {
  if (!evidence || typeof evidence !== "object" || ![1, 2, 3].includes(evidence.workload_version)) return "";
  const number = (field, divisor = 1) => (Number(evidence[field] || 0) / divisor).toFixed(2);
  const memory = evidence.workload_version >= 2
    ? ` · 峰值持有 ${number("peak_live_bytes", 1048576)} MiB · 申请 ${number("allocation_count")} 次 / 释放 ${number("free_count")} 次 · 申请 ${number("achieved_allocation_mib_per_second")} MiB/s · 逻辑读写 ${number("achieved_logical_mib_per_second")} MiB/s · 分配耗时 ${number("allocation_time_ms")} ms`
    : "";
  return `<p class="fault-workload-evidence">${escapeHtml(evidence.execution_thread || "")} · 工作耗时 ${number("work_time_ms")} ms · 最大单次 ${number("max_operation_ms")} ms${memory} · ${evidence.stopped && evidence.released && !evidence.failed ? "工作已停止，资源已释放" : "恢复待确认"}</p>`;
}

function formatFaultWorkloadRequest(fault) {
  const workload = fault?.workload;
  if (!workload) return `请求强度 ${Number(fault?.intensity || 0).toFixed(2)}`;
  if (fault.type === "memory_churn") return `请求：目标 ${workload.target_allocations_per_sec ?? workload.allocation_rate_per_second} 次/s，字节上限 ${workload.max_mib_per_sec ?? workload.allocation_mib_per_second} MiB/s，存活上限 ${workload.max_live_mib} MiB`;
  if (fault.type === "memory_retention") return workload.ramp_up_seconds != null
    ? `请求：${fault.intensity} MiB，增长 ${workload.ramp_up_seconds}s / 保持 ${workload.hold_seconds}s / 释放 ${workload.ramp_down_seconds}s`
    : `请求：持有 ${fault.intensity} MiB，增长时间 ${workload.growth_seconds ?? "自动"} 秒`;
  return `请求：逻辑读写 ${fault.intensity} MiB/s，每批 ${workload.chunk_bytes} 字节`;
}

function renderFaultExecutionReport(report) {
  const labels = { completed: "已确认", limited: "已执行，未达目标", failed: "失败", confirmed: "已确认变化",
    not_observed: "未观察到明显变化", inconclusive: "证据不足", timed_out: "停止确认超时", unconfirmed: "未确认" };
  const execution = report.execution?.status || report.status || "inconclusive";
  const effect = report.performance_observation?.status || "inconclusive";
  const recovery = report.recovery?.status || "unconfirmed";
  const duration = (value) => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toFixed(3);
  const limits = Object.keys(report.execution?.limited_reasons || {}).join("、");
  return `<section class="fault-execution-report"><b>${escapeHtml(report.fault_id || "故障")}</b>
    <p>${escapeHtml(formatFaultWorkloadRequest(report.requested))}</p>
    <div class="fault-meta-grid"><div><span>注入执行</span><strong>${escapeHtml(labels[execution] || execution)}</strong></div>
      <div><span>性能影响</span><strong>${escapeHtml(labels[effect] || effect)}</strong></div>
      <div><span>恢复确认</span><strong>${escapeHtml(labels[recovery] || recovery)}</strong></div></div>
    <p>实际负载 ${duration(report.actual?.duration_seconds)}s · 停止确认 ${duration(report.recovery?.stop_confirmation_seconds)}s${limits ? ` · 受限原因 ${escapeHtml(limits)}` : ""}</p>
    ${report.recovery?.confirmed_after_deadline ? "<p>资源已在超时后释放；本次停止仍判定为超时失败。</p>" : ""}
    ${formatFaultWorkloadEvidence(report.actual)}
    <details><summary>查看独立性能观测</summary><pre>${escapeHtml(JSON.stringify(report.performance_observation || {}, null, 2))}</pre></details>
  </section>`;
}

function defaultChaosClientRole() {
  return els.chaosTopology?.value === "android" ? "android_client" : "windows_client";
}

function chaosTargetOptions(config) {
  const topology = els.chaosTopology?.value || "windows";
  const roles = [];
  const supported = new Set(config.supportedRoleKinds || []);
  if (["windows", "dual_client"].includes(topology) && (!supported.size || supported.has("windows_client"))) roles.push(["windows_client", "Windows Client"]);
  if (["android", "dual_client"].includes(topology) && (!supported.size || supported.has("android_client"))) roles.push(["android_client", "Android Client"]);
  if ((!supported.size && !["gpu", "render_thread_cpu"].includes(config.type)) || supported.has("dedicated_server")) roles.push(["server", "Dedicated Server"]);
  return roles;
}

function renderChaosFaultChain() {
  if (!els.chaosFaultChain) return;
  const directionOptions = [
    ["bidirectional", "双向"],
    ["source_to_target", "客户端 → 服务器"],
    ["target_to_source", "服务器 → 客户端"],
  ];
  els.chaosFaultChain.innerHTML = chaosFaultChain.map((fault, index) => {
    const config = { ...chaosFaultTypes[fault.type], type: fault.type };
    const selectedGroup = chaosFaultGroup(fault.type);
    const groupOptions = chaosFaultGroups.map((group) => `<option value="${escapeHtml(group.key)}">${escapeHtml(group.label)}</option>`).join("");
    const selectedGroupTypes = chaosFaultGroups.find((group) => group.key === selectedGroup)?.types || [];
    const typeOptions = selectedGroupTypes
      .filter((type) => chaosFaultTypes[type])
      .map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(chaosFaultTypes[value].label)}</option>`)
      .join("");
    const isNetwork = config.category === "network";
    const targetOptions = chaosTargetOptions(config);
    if (!isNetwork && !targetOptions.some(([value]) => value === fault.target_role_id)) {
      fault.target_role_id = targetOptions[0]?.[0] || defaultChaosClientRole();
    }
    const strength = fault.workload && fault.type === "memory_churn"
      ? `<label><span>分配量上限</span><div class="fault-input-unit"><input type="number" min="0.001" max="512" value="${Number(fault.workload.max_mib_per_sec ?? fault.workload.allocation_mib_per_second ?? 64)}" data-workload-field="max_mib_per_sec" /><em>MiB/s</em></div></label>`
      : config.field ? `
      <label><span>${escapeHtml(config.strengthLabel)}</span><div class="fault-input-unit"><input type="number" min="${Number(config.min ?? 1)}" max="${Number(config.max)}" step="${Number(config.step || 1)}" value="${Number(fault[config.field] ?? config.value)}" data-fault-field="${escapeHtml(config.field)}" /><em>${escapeHtml(config.unit)}</em></div></label>` : `
      <div class="chaos-disconnect-note"><b>完全中断游戏网络</b><span>持续时间结束后自动恢复连接流量</span></div>`;
    const routingField = isNetwork
      ? `<label><span>作用方向</span><select data-fault-field="direction">${directionOptions.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></label>`
      : `<label><span>目标角色</span><select data-fault-field="target_role_id">${targetOptions.map(([value, label]) => `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`).join("")}</select></label>`;
    const patternField = !isNetwork && !(fault.type === "memory_retention" && fault.workload?.ramp_up_seconds != null) ? `<label><span>故障形态</span><select data-fault-field="pattern">${config.patterns.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(({ sustained: "持续", burst: "周期突发", ramp: "渐进增强", step: "瞬时驻留", growth: "渐进增长", recover: "增长后释放" })[value] || value)}</option>`).join("")}</select></label>` : "";
    const assetField = config.requiresAsset ? `<label class="chaos-node-field-wide"><span>软资源路径</span><input data-fault-field="asset_path" value="${escapeHtml(fault.asset_path || "")}" placeholder="/Game/.../Asset.Asset" /></label>` : "";
    const orderingNote = config.mustBeFirst ? `<p class="chaos-order-note">冷加载属于启动前置条件，只能绑定到第 0 个回放动作。</p>` : "";
    return `<article class="chaos-fault-node" data-fault-index="${index}">
      <header><span class="chaos-node-index">＋</span><div><strong>${escapeHtml(config.label)}</strong><small>${escapeHtml(config.provider)} · 与本窗口其他故障同时发生</small></div><div class="chaos-node-actions"><button type="button" title="删除" data-fault-action="remove" ${chaosFaultChain.length === 1 ? "disabled" : ""}>×</button></div></header>
      <div class="chaos-node-fields">
        <label><span>故障大类</span><select data-fault-field="group">${groupOptions}</select></label>
        <label><span>具体故障</span><select data-fault-field="type">${typeOptions}</select></label>
        ${routingField}
        ${strength}
      </div>
      ${orderingNote}
      <details class="chaos-node-advanced"><summary>高级参数</summary><div class="chaos-node-fields">
          ${patternField}
          <label><span>收敛阈值</span><div class="fault-input-unit"><input type="number" min="10" max="10000" step="10" value="${Number(fault.max_position_error_2d)}" data-fault-field="max_position_error_2d" /><em>uu</em></div></label>
          ${assetField}
          ${renderFaultWorkloadFields(fault.type, fault.workload)}
        </div></details>
    </article>`;
  }).join("");
  els.chaosFaultChain.querySelectorAll("[data-fault-index]").forEach((node, index) => {
    node.querySelector('[data-fault-field="group"]').value = chaosFaultGroup(chaosFaultChain[index].type);
    node.querySelector('[data-fault-field="type"]').value = chaosFaultChain[index].type;
    const route = node.querySelector('[data-fault-field="direction"], [data-fault-field="target_role_id"]');
    if (route) route.value = route.dataset.faultField === "direction" ? chaosFaultChain[index].direction : chaosFaultChain[index].target_role_id;
    const pattern = node.querySelector('[data-fault-field="pattern"]');
    if (pattern) pattern.value = chaosFaultChain[index].pattern;
  });
  renderChaosFaultChainSummary();
}

function renderChaosFaultChainSummary() {
  if (!els.chaosFaultChainSummary) return;
  const faultSeconds = Number(els.chaosWindowDuration?.value || 5);
  const recoverySeconds = Number(els.chaosWindowRecovery?.value || 10);
  const anchor = chaosSemanticTimeline?.actions?.find((item) => item.start_action_index === chaosAnchorActionIndex);
  els.chaosFaultChainSummary.innerHTML = `<span><b>${chaosFaultChain.length}</b> 个并行故障</span><span>共同持续 <b>${faultSeconds.toFixed(0)}s</b></span><span>恢复观察 <b>${recoverySeconds.toFixed(0)}s</b></span><span>锚点 <b>${escapeHtml(anchor?.label || (els.chaosRecording?.value ? `动作 #${chaosAnchorActionIndex}` : "稳态后"))}</b></span>`;
}

function renderChaosBehaviorTimeline() {
  if (!els.chaosBehaviorTimeline) return;
  const actions = chaosSemanticTimeline?.actions || chaosSemanticTimeline?.segments || [];
  const categories = chaosSemanticTimeline?.categories || [];
  if (!actions.length) {
    els.chaosBehaviorTimeline.innerHTML = '<div class="chaos-timeline-empty">选择录制测试用例后，这里会把大量原始动作压缩成可点击的语义时间轴。</div>';
    return;
  }
  if (!categories.some((item) => item.key === chaosActionCategory)) {
    chaosActionCategory = categories[0]?.key || actions[0].category;
  }
  const visibleActions = actions.filter((item) => item.category === chaosActionCategory);
  const duration = Math.max(Number(chaosSemanticTimeline.duration_seconds || 0), 0.1);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => `<span style="left:${ratio * 100}%">${(duration * ratio).toFixed(1)}s</span>`).join("");
  els.chaosBehaviorTimeline.innerHTML = `<div class="chaos-action-categories">${categories.map((category) => `<button type="button" data-chaos-category="${escapeHtml(category.key)}" class="${category.key === chaosActionCategory ? "is-selected" : ""}">${escapeHtml(category.label)} <b>${category.count}</b></button>`).join("")}</div>
    <div class="chaos-action-graph">
      <div class="chaos-action-axis"><i></i><div>${ticks}</div></div>
      <div class="chaos-action-rows">${visibleActions.map((item) => {
    const left = Math.min(99, Math.max(0, Number(item.start_seconds || 0) / duration * 100));
    const rawWidth = (Number(item.end_seconds || 0) - Number(item.start_seconds || 0)) / duration * 100;
    const width = Math.min(Math.max(1.2, rawWidth), 100 - left);
    const selected = Number(item.start_action_index) === Number(chaosAnchorActionIndex);
    const actionDurationMs = Math.max(0, (Number(item.end_seconds || 0) - Number(item.start_seconds || 0)) * 1000);
    return `<button type="button" class="chaos-action-row kind-${escapeHtml(item.kind)} ${selected ? "is-selected" : ""}" data-chaos-anchor="${item.start_action_index}" title="动作 #${item.start_action_index}，由 ${item.sample_count || 1} 个运行时事件组成"><strong>${escapeHtml(item.label)}</strong><div class="chaos-action-lane"><i style="left:${left}%;width:${width}%"></i><b style="left:${left}%"></b></div><small>${Number(item.start_seconds).toFixed(3)}s · ${actionDurationMs.toFixed(0)}ms</small></button>`;
  }).join("")}</div>
    </div><div class="chaos-semantic-meta"><span>${escapeHtml(chaosSemanticTimeline.name)} · 当前 ${visibleActions.length} 次动作 / 原始 ${chaosSemanticTimeline.action_count} 事件</span><b>点击一条动作线，选择在该动作执行前注入</b></div>`;
}

async function loadChaosSemanticTimeline() {
  const recordingId = els.chaosRecording?.value || "";
  chaosSemanticTimeline = null;
  chaosAnchorActionIndex = 0;
  chaosActionCategory = "combat";
  renderChaosBehaviorTimeline();
  if (!recordingId) {
    renderChaosFaultChainSummary();
    return;
  }
  els.chaosBehaviorTimeline.innerHTML = '<div class="chaos-timeline-empty">正在分析录制动作…</div>';
  try {
    chaosSemanticTimeline = await getJson(`/api/chaos/recordings/${encodeURIComponent(recordingId)}/timeline`);
    chaosAnchorActionIndex = Number(chaosSemanticTimeline.suggested_anchor_action_index || 0);
    chaosActionCategory = chaosSemanticTimeline.actions?.find((item) => Number(item.start_action_index) === chaosAnchorActionIndex)?.category
      || chaosSemanticTimeline.categories?.[0]?.key
      || "combat";
    renderChaosBehaviorTimeline();
    renderChaosFaultChainSummary();
  } catch (error) {
    els.chaosBehaviorTimeline.innerHTML = `<div class="chaos-timeline-empty is-error">动作分析失败：${escapeHtml(error.message)}</div>`;
  }
}

function readChaosCase() {
  const raw = els.chaosCaseJson?.value.trim();
  if (!raw) throw new Error("请先生成或粘贴测试用例 JSON");
  try {
    return JSON.parse(raw);
  } catch (error) {
    throw new Error(`JSON 格式错误：${error.message}`);
  }
}

function renderChaosExperiments(experiments) {
  latestChaosExperiments = Array.isArray(experiments) ? experiments : [];
  if (!els.chaosExperimentList) return;
  els.chaosExperimentCount.textContent = String(latestChaosExperiments.length);
  els.chaosSaveExperimentVersionBtn.disabled = !activeChaosExperimentId;
  if (!latestChaosExperiments.length) {
    els.chaosExperimentList.innerHTML = '<div class="empty-state"><strong>还没有保存的实验</strong><span>先生成用例，再保存到实验库。</span></div>';
    return;
  }
  els.chaosExperimentList.innerHTML = latestChaosExperiments.map((experiment) => `
    <article class="chaos-experiment-card ${experiment.experiment_id === activeChaosExperimentId ? "is-active" : ""}">
      <div><strong>${escapeHtml(experiment.name)}</strong><span>v${Number(experiment.version)} · ${escapeHtml(experiment.owner || "未指定负责人")}</span></div>
      <code>${escapeHtml(String(experiment.plan_digest || "").slice(0, 12))}</code>
      <div class="chaos-experiment-tags">${(experiment.tags || []).map((tag) => `<i>${escapeHtml(tag)}</i>`).join("") || "<i>无标签</i>"}</div>
      <div class="button-row"><button type="button" class="secondary-button compact-button" data-load-chaos-experiment="${escapeHtml(experiment.experiment_id)}">载入</button><button type="button" class="secondary-button compact-button" data-versions-chaos-experiment="${escapeHtml(experiment.experiment_id)}">版本</button><button type="button" class="secondary-button compact-button" data-copy-chaos-experiment="${escapeHtml(experiment.experiment_id)}">复制</button><button type="button" class="primary-button compact-button" data-run-chaos-experiment="${escapeHtml(experiment.experiment_id)}">执行 v${Number(experiment.version)}</button></div>
    </article>`).join("");
}

async function refreshChaosExperiments() {
  renderChaosExperiments(await getJson("/api/chaos/experiments"));
}

function chaosExperimentMetadata() {
  const name = els.chaosExperimentName.value.trim();
  if (!name) throw new Error("请填写实验名称");
  return {
    name,
    owner: els.chaosExperimentOwner.value.trim(),
    tags: els.chaosExperimentTags.value.split(/[,，]/).map((item) => item.trim()).filter(Boolean),
  };
}

function renderChaosPlan(plan) {
  if (!els.chaosPlanPreview || !plan) return;
  const roles = plan.topology?.roles || [];
  const faults = plan.faults || [];
  const actions = plan.actions || [];
  const assertions = plan.assertions || [];
  const ueFaults = actions.filter((action) => action.action === "start_performance_fault");
  const timelineFaults = [
    ...faults.map((fault) => ({ id: fault.fault_id, type: fault.type, detail: fault.direction, start: Number(fault.planned_start_seconds), duration: Number(fault.duration_seconds), provider: chaosFaultTypes[fault.type]?.provider || "网络注入器" })),
    ...ueFaults.map((action) => ({ id: action.parameters?.fault?.id || action.action_id, type: action.parameters?.fault?.type || "ue_fault", detail: action.role_id, start: Number(action.at_seconds), duration: Number(action.parameters?.fault?.duration_seconds || 0), provider: "LyraTestAgent" })),
  ].sort((a, b) => a.start - b.start);
  els.chaosPlanPreview.innerHTML = `
    <div class="chaos-plan-summary">
      <article><span>角色</span><strong>${roles.length}</strong></article>
      <article><span>故障节点</span><strong>${timelineFaults.length}</strong></article>
      <article><span>动作</span><strong>${actions.length}</strong></article>
      <article><span>断言</span><strong>${assertions.length}</strong></article>
    </div>
    <div class="chaos-plan-meta"><span>总时长 ${Number(plan.total_duration_seconds || 0).toFixed(1)} 秒</span><details><summary>计划标识</summary><code>${escapeHtml(plan.digest || "")}</code></details></div>
    <ol class="chaos-timeline-list">
      ${timelineFaults.map((fault) => `<li><b>${escapeHtml(chaosFaultTypes[fault.type]?.label || fault.type)}</b><span>${escapeHtml(({ bidirectional: "双向链路", source_to_target: "客户端 → 服务器", target_to_source: "服务器 → 客户端", windows_client: "Windows Client", android_client: "Android Client", server: "Dedicated Server" })[fault.detail] || fault.detail)} · ${escapeHtml(fault.provider)}</span><small>${fault.start.toFixed(1)}s → ${(fault.start + fault.duration).toFixed(1)}s</small></li>`).join("")}
    </ol>`;
}

const chaosObservationPages = new Map();

function renderChaosRuns(runs) {
  if (!els.chaosRunList) return;
  latestChaosRuns = Array.isArray(runs) ? runs : [];
  els.chaosRunCount.textContent = String(latestChaosRuns.length);
  if (els.chaosToggleRuns) {
    els.chaosToggleRuns.hidden = latestChaosRuns.length <= 3;
    els.chaosToggleRuns.textContent = chaosRunsExpanded
      ? "收起"
      : `展开全部（${latestChaosRuns.length}）`;
  }
  if (!latestChaosRuns.length) {
    els.chaosRunList.innerHTML = '<div class="empty-state"><strong>还没有混沌运行</strong><span>生成并执行第一个客户端—服务端用例。</span></div>';
    return;
  }
  const displayedRuns = chaosRunsExpanded ? latestChaosRuns : latestChaosRuns.slice(0, 3);
  const labels = {
    queued: "排队中", running: "执行中", canceling: "取消中", recovering: "恢复环境中", passed: "通过", assertions_failed: "断言失败",
    failed: "运行失败", canceled: "已取消", faults_executed: "故障已执行", topology_validated: "拓扑已验证",
    precondition_failed: "前置条件失败", cleanup_failed: "环境清理失败",
    inconclusive: "证据不足", interrupted: "执行中断·资源隔离", cleanup_acknowledged: "已人工确认清理",
  };
  els.chaosRunList.innerHTML = displayedRuns.map((run) => {
    const result = run.result || {};
    const assertionCount = Number(result.assertion_count || 0);
    const passCount = Number(result.assertion_pass_count || 0);
    const failedAssertions = (result.assertion_results || []).filter((item) => !item.passed);
    const actionResults = result.action_results || [];
    const replayEvidence = actionResults.find((item) => item.action === "start_replay")?.receipt || {};
    const movementEvidence = actionResults.find((item) => Number.isFinite(Number(item.receipt?.displacement_2d)))?.receipt || {};
    const authorityDuring = actionResults.find((item) => item.action === "query_authority_pair" && item.receipt?.phase === "during_fault")?.receipt || {};
    const authorityRecovery = actionResults.find((item) => item.action === "query_authority_pair" && item.receipt?.phase === "recovery")?.receipt || {};
    const performanceEvidence = actionResults.filter((item) => item.action === "stop_performance_fault" && item.receipt);
    const actionTimeline = result.action_timeline || [];
    actionTimeline.filter((item) => item.event === "performance_fault_cleanup").forEach((cleanup) => {
      if (performanceEvidence.some((item) => item.receipt?.fault_id === cleanup.fault_id)) return;
      const started = actionTimeline.find((item) => item.action === "start_performance_fault" && item.receipt?.fault_id === cleanup.fault_id);
      performanceEvidence.push({
        action: "stop_performance_fault",
        role_id: cleanup.role_id,
        receipt: {
          fault_id: cleanup.fault_id,
          fault_type: started?.receipt?.fault_type || cleanup.receipt?.fault_type,
          started_event: started?.receipt?.started_event || {},
          stopped_event: cleanup.receipt || {},
          restored: cleanup.receipt?.event === "performance_fault_stopped",
        },
      });
    });
    const networkFaultResults = (result.fault_results || []).filter((item) => item.start_event?.applied_settings);
    const networkTimeline = result.network_fault_timeline || [];
    networkTimeline.filter((item) => item.phase === "started" && item.runtime_event?.applied_settings).forEach((started) => {
      if (networkFaultResults.some((item) => item.fault_id === started.fault_id)) return;
      const stopped = networkTimeline.find((item) => item.fault_id === started.fault_id && ["stopped", "cleanup"].includes(item.phase));
      networkFaultResults.push({
        fault_id: started.fault_id,
        fault_type: started.fault_type,
        start_event: started.runtime_event,
        stop_event: stopped?.runtime_event || {},
      });
    });
    const canCancel = ["queued", "running"].includes(run.status);
    const progress = result.progress || {};
    const progressPercent = Number(progress.percent || (run.status === "passed" ? 100 : 0));
    const performanceEvidenceHtml = performanceEvidence.map((item) => {
      const receipt = item.receipt || {};
      const config = chaosFaultTypes[receipt.fault_type] || { label: receipt.fault_type };
      const intensity = Number(receipt.started_event?.actual_intensity || 0);
      const stopped = receipt.stopped_event || {};
      const workloadHtml = formatFaultWorkloadEvidence(stopped.workload_evidence);
      const diskEvidence = receipt.fault_type === "disk_io"
        ? ` · 累计同步读写 ${(Number(stopped.processed_bytes || 0) / 1048576).toFixed(1)} MB / ${Number(stopped.operation_count || 0)} 次操作`
        : "";
      const churnEvidence = receipt.fault_type === "memory_churn" && !stopped.workload_evidence
        ? ` · 分配/释放 ${Number(stopped.operation_count || 0)} 次操作（旧协议）`
        : "";
      const gcEvidence = receipt.fault_type === "forced_gc"
        ? ` · 实际完成 ${Number(stopped.operation_count || 0)} 次 GC`
        : "";
      const hitchEvidence = receipt.fault_type === "game_thread_hitch"
        ? ` · 实际制造 ${Number(stopped.operation_count || 0)} 次卡顿`
        : "";
      const timeEvidence = receipt.fault_type === "world_time_dilation"
        ? ` · 恢复倍率 ${Number(stopped.restored_value || 0).toFixed(2)}x（${stopped.restoration_verified ? "已校验" : "未确认"}）`
        : "";
      const overlayEvidence = (receipt.overlay || []).some((entry) => entry.shown)
        ? " · 游戏内提示已广播"
        : "";
      const capabilityVerified = receipt.capabilities?.[receipt.fault_type] === true ? " · 运行时能力已确认" : "";
      const strengthText = stopped.workload_evidence?.workload_version >= 2 && receipt.fault_type === "memory_churn"
        ? `分配预算 ${Number(receipt.requested_fault?.workload?.max_mib_per_sec ?? receipt.requested_fault?.workload?.allocation_mib_per_second ?? 64)} MiB/s`
        : `请求强度 ${intensity.toFixed(2)}`;
      return `<li><b>${escapeHtml(config.label || receipt.fault_type)}</b><span>${escapeHtml(item.role_id || "目标角色")} · ${strengthText}${diskEvidence}${churnEvidence}${gcEvidence}${hitchEvidence}${timeEvidence}${overlayEvidence}${capabilityVerified} · ${receipt.restored ? "已恢复" : "恢复失败"}</span>${receipt.fault_report ? renderFaultExecutionReport(receipt.fault_report) : workloadHtml}</li>`;
    }).join("");
    let networkEvidenceHtml = networkFaultResults.map((item) => {
      const applied = item.start_event?.applied_settings || {};
      const traffic = item.stop_event?.traffic || {};
      const overlayEvidence = (item.start_overlay || []).some((entry) => entry.shown)
        ? " · 游戏内提示已广播"
        : "";
      if (item.fault_type === "bandwidth_limit") {
        const delayedPackets = Number(traffic.upstream_delayed_packets || 0) + Number(traffic.downstream_delayed_packets || 0);
        const pendingBytes = Number(traffic.upstream_pending_bytes || 0) + Number(traffic.downstream_pending_bytes || 0);
        return `<li><b>带宽限制</b><span>${Number(applied.bandwidth_kbps || 0)} Kbps · ${escapeHtml(applied.direction || "bidirectional")} · 上行 ${Number(traffic.upstream_kbps || 0).toFixed(1)} Kbps / ${Number(traffic.upstream_bytes || 0)} B · 下行 ${Number(traffic.downstream_kbps || 0).toFixed(1)} Kbps / ${Number(traffic.downstream_bytes || 0)} B · 延迟 ${delayedPackets} 包 · 待发送 ${pendingBytes} B${overlayEvidence} · 已恢复透明转发</span></li>`;
      }
      return `<li><b>${escapeHtml(chaosFaultTypes[item.fault_type]?.label || "网络故障")}</b><span>发送丢包 ${Number(applied.outgoing_loss_percent || 0)}% · 接收丢包 ${Number(applied.incoming_loss_percent || 0)}% · 延迟 ${Number(applied.outgoing_latency_ms || 0)}ms${overlayEvidence}</span></li>`;
    }).join("");
    if (authorityRecovery.alignment_method) {
      networkEvidenceHtml += `<li><b>权威状态时间对齐</b><span>${escapeHtml(authorityRecovery.alignment_method)} · 采样跨度 ${Number(authorityRecovery.sample_skew_ms || 0).toFixed(1)} / ${Number(authorityRecovery.max_sample_skew_ms || 0).toFixed(1)} ms · ${authorityRecovery.evidence_complete === false ? "证据不足" : "有效"}</span></li>`;
    }
    const hasNetworkEvidence = networkFaultResults.length > 0;
    const hasActionEvidence = Boolean(replayEvidence.action_count || performanceEvidence.length || hasNetworkEvidence);
    const failedRun = ["assertions_failed", "failed", "precondition_failed", "cleanup_failed", "interrupted"].includes(run.status);
    const verdictLabels = { valid: "有效", inconclusive: "无法判断", passed: "通过", failed: "失败", completed: "清理完成", unconfirmed: "待核实", manually_confirmed: "人工确认" };
    const observations = chaosObservationPages.get(run.id);
    const unifiedTimeline = result.unified_timeline?.items || [];
    const unifiedTimelineHtml = unifiedTimeline.length
      ? `<details><summary>统一事件时间线（${Number(result.unified_timeline.total || unifiedTimeline.length)}）</summary><ol class="chaos-timeline-list">${unifiedTimeline.map((item) => `<li><b>${escapeHtml(item.id || item.kind)}</b><span>${escapeHtml(item.kind)} · ${escapeHtml(item.phase || "")} ${item.metric ? `· ${escapeHtml(item.metric)}` : ""}${item.passed === false ? ` · 失败：${escapeHtml(item.error || "不满足预期")}` : ""}</span><small>${item.timestamp_ns ? `${(Number(item.timestamp_ns) / 1000000000).toFixed(3)}s` : "无时间戳"}</small></li>`).join("")}</ol>${result.unified_timeline.truncated ? "<p>页面仅显示最近 500 条，完整记录见运行产物。</p>" : ""}</details>`
      : "";
    return `<article class="chaos-run-card ${run.status === "passed" ? "is-passed" : failedRun ? "is-failed" : ""}">
      <header><div><label><input type="checkbox" data-compare-chaos-run="${escapeHtml(run.id)}" /> 对比</label><strong>${escapeHtml(run.experiment_name || run.plan?.name || run.plan?.case_id || run.id)}</strong><small>${run.experiment_id ? `实验 v${Number(run.experiment_version)} · ` : ""}${run.campaign_id ? `${escapeHtml(run.variant_name)} #${Number(run.repeat_index)}${run.is_control ? " · 基线" : ""} · ` : ""}${escapeHtml(run.id)}</small></div><span class="status ${statusClass(failedRun ? "failed" : run.status)}">${escapeHtml(labels[run.status] || run.status)}</span></header>
      <div class="chaos-run-stats"><span>故障 <b>${Number(result.fault_count || 0)}</b></span><span>动作 <b>${Number(result.action_count || 0)}</b></span><span>断言 <b>${passCount}/${assertionCount}</b></span>${performanceEvidence.length ? `<span>UE 内部故障 <b>${performanceEvidence.length}</b></span>` : ""}${replayEvidence.action_count ? `<span>回放 <b>${Number(replayEvidence.action_count)}</b></span>` : ""}${Number.isFinite(Number(movementEvidence.displacement_2d)) ? `<span>故障中位移 <b>${Number(movementEvidence.displacement_2d).toFixed(1)}</b></span>` : ""}${Number.isFinite(Number(authorityRecovery.position_error_2d)) ? `<span>恢复后权威误差 <b>${Number(authorityRecovery.position_error_2d).toFixed(1)}</b></span>` : ""}</div>
      ${canCancel ? `<div class="chaos-run-progress"><div><i style="width:${Math.max(2, Math.min(100, progressPercent))}%"></i></div><span>${escapeHtml(progress.message || "等待执行资源")} · ${progressPercent}%</span></div>` : ""}
      <p>${escapeHtml(run.error || result.message || (canCancel ? "等待 Worker 执行" : labels[run.status] || run.status))}</p>
      ${unifiedTimelineHtml}
      ${result.experiment_validity ? `<div class="chaos-run-stats"><span>实验 <b>${escapeHtml(verdictLabels[result.experiment_validity] || result.experiment_validity)}</b></span><span>业务 <b>${escapeHtml(verdictLabels[result.business_outcome] || result.business_outcome)}</b></span><span>环境 <b>${escapeHtml(verdictLabels[result.cleanup_status] || result.cleanup_status)}</b></span></div>` : ""}
      ${result.cleanup_errors?.length ? `<details open><summary>需要处理的清理问题</summary><ul>${result.cleanup_errors.map((error) => `<li>${escapeHtml(error)}</li>`).join("")}</ul></details>` : ""}
      ${["cleanup_failed", "interrupted"].includes(run.status) ? `<p>本次运行使用的资源已隔离。请核实故障已撤销、游戏进程已停止，失联 Worker 已停止后，再确认恢复。</p><button type="button" class="secondary-button compact-button" data-ack-chaos-cleanup="${escapeHtml(run.id)}">确认环境恢复并解除隔离</button>` : ""}
      ${result.cleanup_acknowledgement ? `<p>恢复记录：${escapeHtml(result.cleanup_acknowledgement.note)} · ${escapeHtml(result.cleanup_acknowledgement.at)}</p>` : ""}
      ${result.missing_assertions?.length ? `<p>未执行断言：${escapeHtml(result.missing_assertions.join("、"))}</p>` : ""}
      ${result.missing_network_business_evidence?.length ? `<p>业务链路证据不足：${escapeHtml(result.missing_network_business_evidence.join("、"))}。需要覆盖故障窗口的录制回放及恢复后的权威状态对照。</p>` : ""}
      ${result.short_faults?.length ? `<p>实际故障时长不足：${escapeHtml(result.short_faults.join("、"))}</p>` : ""}
      ${result.short_control_windows?.length ? `<p>对照观察窗口时长不足：${escapeHtml(result.short_control_windows.join("、"))}</p>` : ""}
      ${failedAssertions.length ? `<details open><summary>失败断言与原因</summary><ul>${failedAssertions.map((item) => `<li><b>${escapeHtml(item.assertion_id)}</b><span>${escapeHtml(item.phase || "")} · ${escapeHtml(item.fault_id || "全局")} · ${escapeHtml(item.metric || "")}：期望 ${escapeHtml(JSON.stringify(item.expected))}，实际 ${escapeHtml(JSON.stringify(item.actual))} · ${escapeHtml(item.error || "不满足预期")}${item.sample_count ? ` · ${Number(item.sample_count)} 次采样 / ${Number(item.elapsed_seconds || 0).toFixed(2)} 秒` : ""}</span></li>`).join("")}</ul></details>` : ""}
      ${(result.assertion_results || []).some((item) => item.sample_count) ? `<details><summary>采样与恢复判定</summary><ul>${result.assertion_results.filter((item) => item.sample_count).map((item) => `<li><b>${escapeHtml(item.assertion_id)}</b><span>${Number(item.sample_count)} 次采样 · 耗时 ${Number(item.elapsed_seconds || 0).toFixed(2)} 秒 · 持续稳定 ${Number(item.stable_seconds || 0).toFixed(2)} 秒 · ${item.passed ? "通过" : "失败"}</span></li>`).join("")}</ul></details>` : ""}
      ${hasActionEvidence ? `<details><summary>动作与故障证据</summary><ul>${replayEvidence.action_count ? `<li><b>${escapeHtml(replayEvidence.recording_name || replayEvidence.recording_id || "录制回放")}</b><span>${Number(replayEvidence.action_count)} 个动作 · ${Number(replayEvidence.duration_seconds || 0).toFixed(1)} 秒 · ${replayEvidence.completed_event ? "已完成" : "执行中"}</span></li>` : ""}${performanceEvidenceHtml}${Number.isFinite(Number(movementEvidence.displacement_2d)) ? `<li><b>人物移动</b><span>故障中位移 ${Number(movementEvidence.displacement_2d).toFixed(1)}，最低要求 ${Number(movementEvidence.minimum_displacement_2d || 0).toFixed(1)}</span></li>` : ""}${Number.isFinite(Number(authorityDuring.position_error_2d)) ? `<li><b>故障中预测偏差</b><span>客户端与服务器相差 ${Number(authorityDuring.position_error_2d).toFixed(1)} Unreal 单位（仅记录，不判失败）</span></li>` : ""}${Number.isFinite(Number(authorityRecovery.position_error_2d)) ? `<li><b>服务器权威收敛</b><span>恢复后误差 ${Number(authorityRecovery.position_error_2d).toFixed(1)} / 阈值 ${Number(authorityRecovery.max_position_error_2d || 0).toFixed(1)} · ${authorityRecovery.passed ? "已收敛" : "未收敛"}</span></li>` : ""}${networkEvidenceHtml}${hasNetworkEvidence ? `<li><b>纠偏可视化</b><span>客户端已启用 UE p.NetShowCorrections，游戏画面会显示网络位置修正标记</span></li>` : ""}</ul></details>` : ""}
      ${observations ? `<details open><summary>原始采样证据（最近 ${observations.items.length} 条）</summary><div style="max-height:320px;overflow:auto"><ul>${observations.items.map((item) => `<li><b>${escapeHtml(item.assertion_id)}</b><span>${escapeHtml(item.phase)} · ${escapeHtml(item.fault_id || "全局")} · ${Number(item.elapsed_seconds || 0).toFixed(2)}s · 期望 ${escapeHtml(JSON.stringify(item.expected))} / 实际 ${escapeHtml(JSON.stringify(item.actual))} · ${item.passed ? "满足" : "不满足"} ${escapeHtml(item.error || "")}</span></li>`).join("") || "暂无采样"}</ul></div></details>` : ""}
      <footer><code>${escapeHtml(run.artifact_dir || "")}</code><a class="secondary-button compact-button" href="/api/chaos/runs/${encodeURIComponent(run.id)}/junit">JUnit</a>${!observations || observations.next_offset !== null ? `<button type="button" class="secondary-button compact-button" data-chaos-observations="${escapeHtml(run.id)}">${observations ? "下一页采样" : "查看采样证据"}</button>` : ""}${canCancel ? `<button type="button" class="secondary-button compact-button" data-cancel-chaos-run="${escapeHtml(run.id)}">取消</button>` : ""}</footer>
    </article>`;
  }).join("");
}

els.chaosToggleRuns?.addEventListener("click", () => {
  chaosRunsExpanded = !chaosRunsExpanded;
  renderChaosRuns(latestChaosRuns);
});

function updateChaosRecordingOptions() {
  if (!els.chaosRecording) return;
  const selected = els.chaosRecording.value;
  const compatible = latestRecordings.filter((recording) =>
    recording.status === "saved"
    && Number(recording.action_count || 0) > 0
    && recording.network_compatible !== false
  );
  els.chaosRecording.innerHTML = [
    '<option value="">不回放动作（仅状态探测，结果无法判断）</option>',
    ...compatible.map((recording) => `<option value="${escapeHtml(recording.id)}">${escapeHtml(recording.name)} · ${recording.action_count} 动作 · Bot ${recording.bot_count ?? 0}</option>`),
  ].join("");
  if (compatible.some((recording) => recording.id === selected)) {
    els.chaosRecording.value = selected;
  }
}

async function followChaosRun(runId) {
  const terminal = new Set(["passed", "assertions_failed", "failed", "canceled", "topology_validated", "faults_executed", "precondition_failed", "cleanup_failed", "inconclusive", "interrupted", "cleanup_acknowledged"]);
  for (let attempt = 0; attempt < 600; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    const run = await getJson(`/api/chaos/runs/${encodeURIComponent(runId)}`);
    renderChaosRuns([run, ...latestChaosRuns.filter((item) => item.id !== run.id)]);
    const progress = run.result?.progress;
    els.chaosBuilderStatus.textContent = progress?.message
      ? `${progress.message}（${progress.percent}%）`
      : `任务 ${runId}：${run.status}`;
    if (!terminal.has(run.status)) continue;
    await refresh();
    if (run.status === "passed") {
      els.chaosBuilderStatus.textContent = `混沌测试通过：${run.id}`;
    } else if (run.status === "assertions_failed") {
      els.chaosBuilderStatus.textContent = `混沌测试完成，但有断言失败：${run.id}`;
    } else if (["failed", "precondition_failed", "cleanup_failed"].includes(run.status)) {
      els.chaosBuilderStatus.textContent = `混沌测试运行失败：${run.error || run.id}`;
    } else {
      els.chaosBuilderStatus.textContent = `混沌测试已结束：${run.status}`;
    }
    return run;
  }
  throw new Error("任务仍在后台执行，页面已停止自动跟踪");
}

async function previewChaosCase() {
  const response = await getJson("/api/chaos/plans/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(readChaosCase()),
  });
  renderChaosPlan(response.plan);
  const ueFaultCount = (response.plan.actions || []).filter((item) => item.action === "start_performance_fault").length;
  els.chaosBuilderStatus.textContent = `验证通过：${response.plan.faults.length + ueFaultCount} 个故障，计划 ${response.plan.digest.slice(0, 12)}…`;
  return response.plan;
}

async function preflightChaosCase() {
  const result = await getJson("/api/chaos/preflight", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ case: readChaosCase() }),
  });
  const failed = (result.checks || []).filter((item) => item.status === "failed");
  const waiting = (result.checks || []).filter((item) => item.status === "waiting");
  const unavailable = (result.checks || []).filter((item) => item.status === "unavailable");
  if (failed.length) {
    throw new Error(`执行前检查失败：${failed.map((item) => item.detail).join("；")}`);
  }
  if (waiting.length) {
    els.chaosBuilderStatus.textContent = `检查通过，可以排队；当前等待：${waiting.map((item) => item.detail).join("；")}`;
  } else if (unavailable.length) {
    els.chaosBuilderStatus.textContent = `静态检查通过，但部分运行时检查不可用：${unavailable.map((item) => item.detail).join("；")}`;
  } else {
    els.chaosBuilderStatus.textContent = `执行前检查通过：${(result.checks || []).length} 项，资源当前可用。`;
  }
  return result;
}

function readLoadTestDefinition() {
  const phases = [...els.loadTestPhaseRows.querySelectorAll("[data-load-phase]")].map((row, index) => {
    const name = row.querySelector("[data-phase-name]").value.trim();
    const targetUsers = Number(row.querySelector("[data-phase-users]").value);
    const durationSeconds = Number(row.querySelector("[data-phase-duration]").value);
    if (!name || !Number.isInteger(targetUsers) || targetUsers < 0 || !Number.isInteger(durationSeconds) || durationSeconds < 1) {
      throw new Error(`第 ${index + 1} 个阶段不完整，请填写名称、非负目标人数和持续秒数`);
    }
    return { name, target_users: targetUsers, duration_seconds: durationSeconds };
  });
  if (!phases.length) throw new Error("至少需要一个压力阶段");
  const behaviorMode = els.loadTestBehavior.value;
  const managed = els.loadTestTopologyMode.value === "managed";
  const movementBehavior = [
    { action: "connect", timeout_seconds: 30 },
    { action: "wait_ready", timeout_seconds: 30 },
    { action: "random_move", duration_seconds: 4, repeat: 2 },
    { action: "wait", duration_seconds: 1 },
  ];
  const combatBehavior = [
    { action: "connect", timeout_seconds: 30 },
    { action: "wait_ready", timeout_seconds: 30 },
    { action: "random_move", duration_seconds: 3 },
    { action: "fire_burst", repeat: 5 },
    { action: "wait_respawn", duration_seconds: 2 },
  ];
  const autonomousCombatBehavior = [
    { action: "connect", timeout_seconds: 30 },
    { action: "wait_ready", timeout_seconds: 30 },
    {
      action: "autonomous_combat",
      parameters: {
        preferred_combat_distance: Number(els.loadTestCombatDistance.value),
        fire_interval_seconds: Number(els.loadTestFireInterval.value),
      },
    },
    { action: "wait_respawn", timeout_seconds: 30 },
  ];
  let actors;
  if (behaviorMode === "movement") {
    actors = [{ name: "network_movement_player", weight: 100, behavior: movementBehavior }];
  } else if (behaviorMode === "scripted_combat") {
    actors = [{ name: "scripted_combat_player", weight: 100, behavior: combatBehavior }];
  } else if (behaviorMode === "autonomous_combat") {
    actors = [{ name: "autonomous_combat_player", weight: 100, behavior: autonomousCombatBehavior }];
  } else {
    const combatWeight = Number(els.loadTestCombatRatio.value);
    if (!Number.isInteger(combatWeight) || combatWeight < 1 || combatWeight > 99) {
      throw new Error("混合模式战斗占比必须是 1 到 99 的整数");
    }
    actors = [
      { name: "network_movement_player", weight: 100 - combatWeight, behavior: movementBehavior },
      { name: "autonomous_combat_player", weight: combatWeight, behavior: autonomousCombatBehavior },
    ];
  }
  return {
    name: els.loadTestName.value.trim(),
    description: "通过平台服务器压测模块创建",
    executor: els.loadTestExecutor.value,
    behavior_mode: behaviorMode,
    target: { server_address: els.loadTestServer.value.trim(), map_name: els.loadTestMap.value.trim() },
    actors,
    phases,
    slo: {
      action_success_rate: Number(els.loadTestSuccessRate.value) / 100,
      p95_latency_ms: Number(els.loadTestP95.value),
    },
    safety: {
      maximum_users: Number(els.loadTestMaxUsers.value),
      abort_error_rate: 0.1,
      abort_consecutive_windows: 3,
      reserve_factor: 0.7,
      sample_interval_seconds: 1,
      bot_start_interval_seconds: 0.1,
    },
    topology: {
      room_count: managed ? Number(els.loadTestRoomCount.value) : 1,
      max_players_per_room: 16,
      native_bots_per_room: managed ? Number(els.loadTestNativeBots.value) : 0,
      launch_local_servers: managed,
      server_host: "127.0.0.1",
      base_port: Number(els.loadTestBasePort.value),
      random_seed: Number(els.loadTestSeed.value),
    },
  };
}

async function validateLoadTestDefinition() {
  const definition = readLoadTestDefinition();
  const result = await getJson("/api/load-testing/scenarios/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(definition),
  });
  const warning = (result.warnings || []).join("；");
  const topology = definition.topology;
  const networkSlots = topology.room_count * topology.max_players_per_room;
  const maximumActors = topology.max_players_per_room + topology.native_bots_per_room;
  els.loadTestBuilderStatus.textContent = `校验通过：${topology.room_count} 个房间，Headless 峰值 ${result.compiled.peak_users}/${networkSlots}，每房间原生 AI ${topology.native_bots_per_room}，最大测试 Actor ${maximumActors}/房，总时长 ${result.compiled.total_duration_seconds} 秒${warning ? `；${warning}` : ""}`;
  return definition;
}

function renderLoadTestRuns(runs) {
  latestLoadTestRuns = Array.isArray(runs) ? runs : [];
  if (!els.loadTestRunList) return;
  els.loadTestRunCount.textContent = String(latestLoadTestRuns.length);
  if (!latestLoadTestRuns.length) {
    els.loadTestRunList.innerHTML = '<div class="empty-state"><strong>还没有压测记录</strong><span>先创建一个模拟场景验证完整流程。</span></div>';
    return;
  }
  const loadStatusLabels = {
    planned: "待执行", queued: "排队中", running: "执行中", completed: "已完成",
    passed: "达标", failed: "失败", canceled: "已取消",
  };
  const confidenceLabels = { high: "高", medium: "中", low: "低", none: "无" };
  const behaviorLabels = { movement: "联网移动", scripted_combat: "联网脚本战斗", autonomous_combat: "联网自主战斗", mixed: "移动 + 联网自主战斗", custom: "自定义行为" };
  els.loadTestRunList.innerHTML = latestLoadTestRuns.map((run, index) => {
    const summary = run.summary || {};
    const definition = run.config_snapshot?.definition || {};
    const topology = summary.topology || definition.topology || {};
    const active = ["queued", "running"].includes(run.status);
    const connectivity = (summary.purpose || run.config_snapshot?.purpose) === "connectivity";
    const behaviorValidation = (summary.purpose || run.config_snapshot?.purpose) === "behavior_validation";
    const blocked = summary.failure_stage === "preflight" && run.status === "failed";
    const verified = connectivity && summary.connection_verified === true;
    const inconclusive = run.status === "completed" && run.execution_source === "real" && !summary.passed;
    const resultLabel = blocked ? "环境未就绪" : verified ? "连接验证通过" : behaviorValidation && summary.behavior_verified ? "真实负载验证通过" : inconclusive ? (summary.official ? "已找到容量边界" : behaviorValidation ? "部分阶段未达标" : "证据不足") : run.status === "completed" && run.execution_source === "simulated" ? "模拟完成" : run.status === "completed" && summary.passed ? "容量达标" : loadStatusLabels[run.status] || run.status;
    const variant = blocked || inconclusive ? "blocked" : verified || summary.passed ? "passed" : run.status;
    const stamp = new Date(run.started_at || run.created_at || "");
    const timestamp = Number.isNaN(stamp.getTime()) ? "" : stamp.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
    const phases = (run.phases || []).map((phase) => {
      const metrics = phase.metrics || {};
      const actual = metrics.max_active_users == null ? "—" : metrics.max_active_users;
      const p95 = metrics.p95_startup_latency_ms == null ? "—" : `${Number(metrics.p95_startup_latency_ms).toFixed(0)} ms`;
      const actionRate = metrics.observed_action_rate_per_second == null ? "—" : `${Number(metrics.observed_action_rate_per_second).toFixed(1)}/s`;
      const confirmedShots = metrics.node_metrics?.confirmed_shot_count?.total;
      const shotEvidence = confirmedShots == null ? "" : ` · 确认开火 ${Number(confirmedShots).toFixed(0)}`;
      const observedDamage = metrics.node_metrics?.target_damage_observed_count?.total;
      const damageEvidence = observedDamage == null ? "" : ` · 观察到目标掉血 ${Number(observedDamage).toFixed(0)}`;
      const bridgeCount = metrics.node_metrics?.bridge_connected_bot_count?.maximum;
      const joinedCount = metrics.node_metrics?.server_joined_bot_count?.maximum;
      const connectionEvidence = bridgeCount == null ? "" : ` · Bridge 峰值 ${Number(bridgeCount)} / 入服峰值 ${Number(joinedCount || 0)}`;
      return `<li><strong>${escapeHtml(phase.name)}</strong><span>${Number(phase.target_users)} 目标 / ${actual === "—" ? "—" : Number(actual)} 行为已开始${connectionEvidence}</span><span>行为 ${escapeHtml(actionRate)} · 就绪 P95 ${escapeHtml(p95)}${shotEvidence}${damageEvidence}</span><b class="status ${escapeHtml(phase.status)}">${escapeHtml(loadStatusLabels[phase.status] || phase.status)}</b></li>`;
    }).join("");
    const metricsMissing = summary.preflight?.checks?.some((check) => check.name === "server_metrics" && check.status === "failed");
    const outcomeTitle = metricsMissing ? "服务端指标尚未接入" : verified ? "一个真实玩家已完成入服与行为验证" : blocked ? "单 Bot 预检未通过" : behaviorValidation ? "真实 Bot 阶梯负载验证" : inconclusive ? "本次没有形成完整容量结论" : connectivity ? "单 Bot 连接验证" : run.execution_source === "simulated" ? "模拟流程验证" : "容量压测";
    const outcomeMessage = metricsMissing ? "任务在加压前停止，没有启动 Bot。可先使用单 Bot 连接验证，接入服务端指标后再进行容量压测。" : summary.message?.startsWith("Real run did not") ? "实际入服、行为或服务端指标证据不足，请展开阶段和预检详情。" : summary.message?.startsWith("Simulated BotClient") ? "已完成模拟流程；真实容量需要使用联网 Bot 和服务端指标验证。" : summary.message || (run.execution_source === "simulated" ? "模拟数据不形成正式容量结论。" : run.status === "failed" ? "执行失败，本次没有可用容量结论；请查看错误和阶段记录。" : run.status === "canceled" ? "执行已取消。" : "运行结束后根据行为和服务端指标生成容量结论。");
    const capacity = `<section class="load-outcome-panel is-${escapeHtml(variant)}"><span class="load-outcome-symbol" aria-hidden="true">${blocked || inconclusive ? "!" : verified || summary.passed ? "✓" : active ? "↗" : "·"}</span><div><strong>${escapeHtml(outcomeTitle)}</strong><p>${escapeHtml(outcomeMessage)}</p></div></section>` + (summary.official
      ? `<div class="load-capacity-summary"><article><span>安全容量</span><strong>${summary.safe_capacity == null ? "—" : Number(summary.safe_capacity)}</strong></article><article><span>推荐容量</span><strong>${summary.recommended_capacity == null ? "—" : Number(summary.recommended_capacity)}</strong></article><article><span>极限点</span><strong>${summary.limit_capacity == null ? "未触发" : Number(summary.limit_capacity)}</strong></article><article><span>结论可信度</span><strong>${escapeHtml(confidenceLabels[summary.confidence] || summary.confidence || "—")}</strong></article></div>`
      : "");
    const preflight = summary.preflight;
    const checkLabels = { server_metrics: "服务端指标", bridge_connection: "平台 Bridge 连接", server_join: "游戏服务器入服", weapon_ready: "武器与弹药就绪", behavior_start: "行为开始", movement: "实际位移", fire: "弹药减少确认开火", autonomous_behavior_start: "自主战斗执行器启动", native_bots: "服务器原生 AI 数量", probe_cleanup: "预检 Bot 离服与回收" };
    const checkStatuses = { passed: "通过", failed: "失败", skipped: "跳过", running: "进行中", canceled: "已取消", warning: "未接入" };
    const preflightLine = preflight && preflight.status !== "skipped"
      ? `<details class="feature-note"${preflight.status === "failed" ? " open" : ""}><summary>加压前预检：${escapeHtml(checkStatuses[preflight.status] || preflight.status)}</summary><ul>${(preflight.checks || []).map((check) => `<li>${escapeHtml(checkLabels[check.name] || check.name)}：${escapeHtml(checkStatuses[check.status] || check.status)}${check.detail ? ` · ${escapeHtml(check.detail)}` : ""}</li>`).join("")}${(preflight.probes || []).map((probe) => `<li>${escapeHtml(probe.room_id || probe.server_address || "单 Bot")} · ${escapeHtml(probe.bot_id || "")}<ul>${(probe.checks || []).map((check) => `<li>${escapeHtml(checkLabels[check.name] || check.name)}：${escapeHtml(checkStatuses[check.status] || check.status)}${check.detail ? ` · ${escapeHtml(check.detail)}` : ""}${check.displacement_cm != null ? ` · ${Number(check.displacement_cm).toFixed(1)} cm` : ""}</li>`).join("")}</ul></li>`).join("")}</ul></details>`
      : "";
    const evidenceGaps = Array.isArray(summary.evidence_gaps) && summary.evidence_gaps.length
      ? `<details class="feature-note"><summary>证据缺口（${summary.evidence_gaps.length}）</summary><ul>${summary.evidence_gaps.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></details>`
      : "";
    const diagnosis = summary.bottleneck_diagnosis;
    const diagnosisLine = diagnosis
      ? `<p class="feature-note"><strong>瓶颈判断：</strong>${escapeHtml(diagnosis.primary?.headline || diagnosis.message || diagnosis.status)}</p>`
      : "";
    const botFailures = Array.isArray(summary.bot_failures) && summary.bot_failures.length
      ? `<details class="feature-note"><summary>Bot 失败详情（最近 ${summary.bot_failures.length} 条）</summary><ul>${summary.bot_failures.map((failure) => `<li>${escapeHtml(failure.room_id || failure.phase || "")} · ${escapeHtml(failure.bot_id)} · ${escapeHtml(failure.detail)}</li>`).join("")}</ul></details>`
      : "";
    const roomDetails = Array.isArray(summary.rooms) && summary.rooms.length
      ? `<details class="feature-note"><summary>房间运行详情（${summary.rooms.length}）</summary><ul>${summary.rooms.map((room) => { const readiness = room.readiness_evidence === "replay_bridge_test_ready" ? "ReplayBridge 已验证 AI" : room.readiness_evidence === "replay_bridge_connected" ? "ReplayBridge 已连接" : "进程存活就绪"; const actualBots = room.actual_native_bots == null ? Number(room.native_bots || 0) : Number(room.actual_native_bots); return `<li>${escapeHtml(room.room_id)} · ${escapeHtml(room.address)} · Headless 名额 ${Number(room.headless_capacity || 0)} · 原生 AI ${actualBots} · ${readiness}</li>`; }).join("")}</ul></details>`
      : "";
    const topologyLine = topology.room_count
      ? `${Number(topology.room_count)} 房间 · Headless 上限 ${Number(topology.max_players_per_room)}/房 · 原生 AI ${Number(topology.native_bots_per_room)}/房 · ${escapeHtml(behaviorLabels[definition.behavior_mode || summary.behavior_mode] || "自定义行为")}`
      : escapeHtml(run.target_address);
    const technical = `<details class="load-technical-details"><summary>错误与产物目录</summary>${run.error ? `<pre>${escapeHtml(run.error)}</pre>` : ""}<code>${escapeHtml(run.artifact_dir || run.id)}</code></details>`;
    const phaseDetails = phases ? `<details class="load-stage-details"${active && !blocked ? " open" : ""}><summary>加压阶段 <span>${(run.phases || []).length} 个阶段</span></summary><ol class="load-phase-list">${phases}</ol></details>` : "";
    const purposeLabel = connectivity ? "连接验证" : behaviorValidation ? "真实负载验证" : "容量压测";
    const card = `<article class="load-test-run-card is-${escapeHtml(variant)}"><header><div><div class="load-run-eyebrow"><span>${purposeLabel}</span><time>${escapeHtml(timestamp)}</time></div><strong>${escapeHtml(definition.name || run.id)}</strong><small>${topologyLine} · ${run.execution_source === "real" ? "真实 Bot" : "模拟 Bot"}</small></div><span class="load-result-badge is-${escapeHtml(variant)}">${escapeHtml(resultLabel)}</span></header>${capacity}${preflightLine}${phaseDetails}<div class="load-run-evidence">${evidenceGaps}${diagnosisLine}${botFailures}${roomDetails}${technical}</div><footer><code title="${escapeHtml(run.id)}">${escapeHtml(run.id.slice(0, 8))}</code>${active ? `<button class="secondary-button" type="button" data-cancel-load-run="${escapeHtml(run.id)}">取消${connectivity ? "验证" : "压测"}</button>` : `<span class="load-run-finished">${purposeLabel}记录</span>`}</footer></article>`;
    return index === 0 || active ? card : `<details class="load-history-record"><summary><div><strong>${escapeHtml(definition.name || run.id)}</strong><span>${escapeHtml(timestamp)} · ${purposeLabel}</span></div><span class="load-result-badge is-${escapeHtml(variant)}">${escapeHtml(resultLabel)}</span></summary>${card}</details>`;
  }).join("");
}

function syncLoadTestTopologyControls() {
  const managed = els.loadTestTopologyMode.value === "managed";
  els.loadTestLaunchServers.checked = managed;
  els.loadTestExternalFields.hidden = managed;
  els.loadTestManagedFields.hidden = !managed;
  els.loadTestServer.disabled = managed;
  const roomCount = managed ? Math.max(1, Number(els.loadTestRoomCount.value) || 1) : 1;
  const maximumUsers = Math.min(128, roomCount * 16);
  els.loadTestMaxUsers.max = String(maximumUsers);
  if (Number(els.loadTestMaxUsers.value) > maximumUsers) {
    els.loadTestMaxUsers.value = String(maximumUsers);
  }
  els.loadTestMaxUsersHint.textContent = managed
    ? `${roomCount} 个房间，共 ${maximumUsers} 个联网名额`
    : "单房间最多 16 人；更多玩家请切换到平台多房间";
  els.loadTestPhaseRows.querySelectorAll("[data-phase-users]").forEach((input) => {
    input.max = String(maximumUsers);
    if (Number(input.value) > maximumUsers) input.value = String(maximumUsers);
  });
  updateLoadTestLiveSummary();
}

function updateLoadTestBehaviorControls() {
  const mixed = els.loadTestBehavior.value === "mixed";
  const autonomous = mixed || els.loadTestBehavior.value === "autonomous_combat";
  els.loadTestCombatRatioField.hidden = !mixed;
  els.loadTestCombatRatio.disabled = !mixed;
  els.loadTestAutonomousFields.hidden = !autonomous;
  els.loadTestCombatDistance.disabled = !autonomous;
  els.loadTestFireInterval.disabled = !autonomous;
}

function updateLoadTestLiveSummary() {
  if (!els.loadTestLiveSummary) return;
  const managed = els.loadTestTopologyMode.value === "managed";
  const roomCount = managed ? Math.max(1, Number(els.loadTestRoomCount.value) || 1) : 1;
  const rows = [...els.loadTestPhaseRows.querySelectorAll("[data-load-phase]")];
  const targets = rows.map((row) => Number(row.querySelector("[data-phase-users]").value) || 0);
  const durations = rows.map((row) => Number(row.querySelector("[data-phase-duration]").value) || 0);
  const values = [roomCount, roomCount * 16, Math.max(0, ...targets), `${durations.reduce((sum, value) => sum + value, 0)} 秒`];
  [...els.loadTestLiveSummary.querySelectorAll("strong")].forEach((item, index) => {
    item.textContent = String(values[index]);
  });
  if (els.loadTestRampPreview) {
    const total = Math.max(1, durations.reduce((sum, duration) => sum + duration, 0));
    const maximum = Math.max(1, ...targets);
    let elapsed = 0;
    const points = [[32, 88]];
    targets.forEach((target, index) => {
      elapsed += durations[index];
      points.push([32 + elapsed / total * 450, 88 - target / maximum * 65]);
    });
    const line = points.map((point, index) => `${index ? "L" : "M"}${point[0].toFixed(1)},${point[1].toFixed(1)}`).join(" ");
    els.loadTestRampPreview.innerHTML = `<svg viewBox="0 0 510 112" role="img" aria-label="预计 ${total} 秒，峰值 ${maximum} 个玩家"><line x1="32" y1="23" x2="482" y2="23" class="load-chart-grid"/><line x1="32" y1="55" x2="482" y2="55" class="load-chart-grid"/><line x1="32" y1="88" x2="482" y2="88" class="load-chart-grid"/><path d="${line} L482,88 L32,88 Z" class="load-chart-area"/><path d="${line}" class="load-chart-line"/>${points.slice(1).map((point) => `<circle cx="${point[0].toFixed(1)}" cy="${point[1].toFixed(1)}" r="3" class="load-chart-point"/>`).join("")}<text x="19" y="27" text-anchor="end">${maximum}</text><text x="19" y="92" text-anchor="end">0</text><text x="32" y="106">0s</text><text x="482" y="106" text-anchor="end">${total}s</text></svg>`;
  }
}

function syncLoadTestRunButtons() {
  if (els.loadTestConnectivityBtn) els.loadTestConnectivityBtn.disabled = loadSubmissionBusy || !loadEnvironment?.connectivity_ready;
  if (els.loadTestCapacityBtn) {
    els.loadTestCapacityBtn.disabled = loadSubmissionBusy || (
      els.loadTestExecutor?.value === "unreal_headless" && els.loadTestExecute?.checked && (!loadEnvironment?.connectivity_ready || (!loadEnvironment?.capacity_ready && !loadEnvironment?.supports_behavior_validation))
    );
    els.loadTestCapacityBtn.textContent = !els.loadTestExecute?.checked ? "保存压测计划" : els.loadTestExecutor?.value !== "unreal_headless" ? "创建模拟任务" : loadEnvironment?.capacity_ready ? "创建容量压测" : "创建真实负载测试";
  }
}

async function refreshLoadTestEnvironment() {
  if (!els.loadTestEnvironmentChecks) return null;
  const generation = ++loadEnvironmentGeneration;
  loadEnvironment = null;
  syncLoadTestRunButtons();
  els.loadTestEnvironmentStatus.textContent = "正在检查当前配置…";
  try {
    const definition = readLoadTestDefinition();
    definition.executor = "unreal_headless";
    const result = await getJson("/api/load-testing/environment", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(definition),
    });
    if (generation !== loadEnvironmentGeneration) return null;
    loadEnvironment = result;
    const labels = { ready: "已准备", missing: "未准备", warning: "待验证" };
    els.loadTestEnvironmentChecks.innerHTML = (result.checks || []).map((check) => `<article class="load-environment-item is-${escapeHtml(check.state)}"><div><i aria-hidden="true">${check.state === "ready" ? "✓" : check.state === "missing" ? "!" : "·"}</i><strong>${escapeHtml(check.label)}</strong><span>${escapeHtml(labels[check.state] || "待检查")}</span></div><p>${escapeHtml(check.message)}</p></article>`).join("");
    els.loadTestEnvironmentStatus.textContent = result.capacity_ready ? "可以创建容量压测；启动时会再次验证实际入服和指标。" : result.connectivity_ready ? "可以验证连接或运行真实负载测试；正式容量结论需要服务端指标。" : "请先处理下方未准备项。";
    syncLoadTestRunButtons();
    return result;
  } catch (error) {
    if (generation !== loadEnvironmentGeneration) return null;
    const oldBackend = /404|Not Found/i.test(error.message);
    els.loadTestEnvironmentStatus.textContent = oldBackend ? "后端尚未加载新功能，请重启后端后重新检查。" : "环境检查不可用，请检查后端连接或场景配置。";
    els.loadTestEnvironmentChecks.innerHTML = `<p class="load-environment-error">${oldBackend ? "重启后端后可使用单 Bot 连接验证。" : escapeHtml(error.message)}</p>`;
    return null;
  }
}

function scheduleLoadTestEnvironment() {
  loadEnvironment = null;
  ++loadEnvironmentGeneration;
  syncLoadTestRunButtons();
  clearTimeout(loadEnvironmentTimer);
  loadEnvironmentTimer = setTimeout(refreshLoadTestEnvironment, 650);
}

function addLoadTestPhase() {
  const rows = els.loadTestPhaseRows.querySelectorAll("[data-load-phase]");
  const lastTarget = rows.length
    ? Number(rows[rows.length - 1].querySelector("[data-phase-users]").value) || 0
    : 0;
  const row = document.createElement("div");
  row.className = "load-phase-row";
  row.dataset.loadPhase = "";
  row.innerHTML = `<input data-phase-name value="阶段 ${rows.length + 1}" aria-label="阶段名称" /><input data-phase-users type="number" min="0" max="${escapeHtml(els.loadTestMaxUsers.max)}" value="${lastTarget}" aria-label="目标玩家数" /><div class="fault-input-unit"><input data-phase-duration type="number" min="1" value="60" aria-label="持续秒数" /><em>秒</em></div><button type="button" class="icon-button" data-remove-load-phase aria-label="删除阶段">×</button>`;
  els.loadTestPhaseRows.appendChild(row);
  row.querySelector("[data-phase-name]").select();
  updateLoadTestLiveSummary();
}

els.loadTestTopologyMode?.addEventListener("change", syncLoadTestTopologyControls);
els.loadTestRoomCount?.addEventListener("input", syncLoadTestTopologyControls);
els.loadTestBehavior?.addEventListener("change", updateLoadTestBehaviorControls);
els.loadTestForm?.addEventListener("input", updateLoadTestLiveSummary);
els.loadTestForm?.addEventListener("input", scheduleLoadTestEnvironment);
els.loadTestForm?.addEventListener("change", scheduleLoadTestEnvironment);
els.loadTestEnvironmentRefresh?.addEventListener("click", refreshLoadTestEnvironment);
els.loadTestConnectivityBtn?.addEventListener("click", () => submitLoadTestRun("connectivity"));
els.loadTestAddPhase?.addEventListener("click", addLoadTestPhase);
els.loadTestPhaseRows?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-remove-load-phase]");
  if (!button) return;
  if (els.loadTestPhaseRows.querySelectorAll("[data-load-phase]").length <= 1) {
    els.loadTestBuilderStatus.textContent = "至少保留一个压力阶段。";
    return;
  }
  button.closest("[data-load-phase]").remove();
  updateLoadTestLiveSummary();
});
updateLoadTestBehaviorControls();
syncLoadTestTopologyControls();
void refreshLoadTestEnvironment();

els.loadTestValidateBtn?.addEventListener("click", async () => {
  els.loadTestValidateBtn.disabled = true;
  try {
    await validateLoadTestDefinition();
  } catch (error) {
    els.loadTestBuilderStatus.textContent = `校验失败：${error.message}`;
  } finally {
    els.loadTestValidateBtn.disabled = false;
  }
});

async function submitLoadTestRun(purpose = "capacity") {
  if (loadSubmissionBusy) return;
  loadSubmissionBusy = true;
  syncLoadTestRunButtons();
  els.loadTestBuilderStatus.textContent = "正在校验并保存场景…";
  try {
    const definition = readLoadTestDefinition();
    if (purpose === "connectivity") definition.executor = "unreal_headless";
    const execute = purpose === "connectivity" || els.loadTestExecute.checked;
    if (definition.executor === "unreal_headless" && execute) {
      const environment = await refreshLoadTestEnvironment();
      if (!environment || !environment.supports_connectivity || !environment.connectivity_ready) {
        throw new Error(purpose === "connectivity" ? "连接环境尚未准备，请查看顶部检查结果。" : "正式容量压测环境尚未准备，可先使用单 Bot 连接验证。");
      }
      if (purpose === "capacity" && !environment.capacity_ready) {
        if (!environment.supports_behavior_validation) throw new Error("后端尚未加载真实负载测试，请重启后端。");
        purpose = "behavior_validation";
      }
    }
    await getJson("/api/load-testing/scenarios/validate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(definition) });
    const scenario = await getJson("/api/load-testing/scenarios", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ definition }),
    });
    const run = await getJson("/api/load-testing/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scenario_id: scenario.id,
        execute,
        priority: 50,
        dispatch_mode: els.loadTestDispatch.value,
        purpose,
      }),
    });
    els.loadTestBuilderStatus.textContent = execute
      ? `${purpose === "connectivity" ? "已创建单 Bot 连接验证" : "已创建容量压测"}，结果将在右侧运行记录中更新。`
      : `已保存场景 v${scenario.version} 和计划 ${run.id}。`;
    await refresh();
  } catch (error) {
    els.loadTestBuilderStatus.textContent = `创建失败：${error.message}`;
  } finally {
    loadSubmissionBusy = false;
    syncLoadTestRunButtons();
  }
}

els.loadTestForm?.addEventListener("submit", (event) => {
  event.preventDefault();
  void submitLoadTestRun();
});

els.loadTestRunList?.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-cancel-load-run]");
  if (!button) return;
  button.disabled = true;
  try {
    await getJson(`/api/load-testing/runs/${encodeURIComponent(button.dataset.cancelLoadRun)}/cancel`, { method: "POST" });
    await refresh();
  } catch (error) {
    button.disabled = false;
    window.alert(`取消失败：${error.message}`);
  }
});

async function refresh() {
  void refreshServiceConnections();
  const [
    devices,
    runs,
    summary,
    project,
    maps,
    nextSuites,
    nextTargets,
    automationRuns,
    buildGraphRuns,
    categories,
    testCases,
    testCaseRuns,
    runBatches,
    recordings,
    ciPipelines,
    ciPlans,
    ciLeases,
    ciSummary,
    executionJobs,
    executionResources,
    performanceDiagnoses,
    performanceFaultRuns,
    chaosFaultCatalog,
    chaosExperiments,
    chaosRuns,
    loadTestRuns,
    investigations,
  ] =
    await Promise.all([
      getJson("/api/devices"),
      getJson("/api/runs"),
      getJson("/api/reports/summary"),
      getJson("/api/project"),
      getJson("/api/project/maps"),
      getJson("/api/automation/suites"),
      getJson("/api/automation/targets"),
      getJson("/api/automation/runs"),
      getJson("/api/buildgraph/runs"),
      getJson("/api/test-case-categories"),
      getJson("/api/test-cases"),
      getJson("/api/test-case-runs?page=1&page_size=100"),
      getJson("/api/test-run-batches?page=1&page_size=20"),
      getJson("/api/recordings"),
      getJson("/api/ci/pipelines?page=1&page_size=50"),
      getJson("/api/ci/test-plans"),
      getJson("/api/ci/device-leases"),
      getJson("/api/ci/summary"),
      getJson("/api/execution/jobs?kind=test_case_run&page=1&page_size=50"),
      getJson("/api/execution/resources"),
      getJson(`/api/performance/diagnoses?limit=12&target_fps=${encodeURIComponent(els.performanceDiagnosisTargetFps?.value || 60)}`),
      getJson("/api/performance-faults/runs"),
      getJson("/api/chaos/fault-catalog"),
      getJson("/api/chaos/experiments"),
      getJson(`/api/chaos/runs${els.chaosRunStatusFilter?.value ? `?status=${encodeURIComponent(els.chaosRunStatusFilter.value)}` : ""}`),
      getJson("/api/load-testing/runs"),
      getJson("/api/agent-investigations?project_id=default&limit=50"),
    ]);

  renderDevices(devices);
  renderRuns(runs.reverse());
  renderSummary(summary);
  renderProject(project);
  renderPerformanceFaultRuns(performanceFaultRuns);
  applyChaosFaultCatalog(chaosFaultCatalog);
  renderChaosFaultChain();
  renderChaosExperiments(chaosExperiments);
  renderChaosRuns(chaosRuns);
  renderLoadTestRuns(loadTestRuns);
  renderInvestigations(investigations.items || []);
  renderMaps(maps, project.default_map);
  renderSuites(nextSuites);
  renderTargets(nextTargets);
  latestAutomationRuns = automationRuns;
  renderAutomationRuns(automationRuns);
  renderBuildGraphRuns(buildGraphRuns);
  renderCaseCategories(categories);
  latestCaseRuns = Array.isArray(testCaseRuns) ? testCaseRuns : testCaseRuns.items || [];
  renderSceneLayerResults(latestCaseRuns);
  renderSceneLayerCaseOptions(testCases);
  renderCases(testCases);
  renderRunBatchComposer();
  renderRunBatches(runBatches);
  renderPerformanceDiagnosisCases(testCases);
  renderPerformanceDiagnoses(performanceDiagnoses);
  renderRecordings(recordings);
  updateChaosRecordingOptions();
  renderCiData(ciPipelines, ciPlans, ciLeases, ciSummary);
  renderExecutionData(executionJobs, executionResources);
  renderCurrentCaseRun(latestCaseRuns.find((run) => run.id === activeCaseRunId));
  loadAgentDrafts();
  scheduleRefreshIfRunning([...runs, ...latestCaseRuns], [
    ...automationRuns,
    ...buildGraphRuns,
    ...(ciPipelines.items || []),
    ...(executionJobs.items || []),
    ...(runBatches.items || []),
    ...chaosRuns,
    ...loadTestRuns,
  ]);
}

async function loadCaseRuns() {
  if (!activeCaseRunId) {
    renderCurrentCaseRun(null);
    return;
  }
  els.caseRunList.innerHTML = '<p class="step">正在加载本次执行...</p>';
  try {
    const run = await getJson(`/api/test-case-runs/${encodeURIComponent(activeCaseRunId)}`);
    renderCurrentCaseRun(run);
    scheduleRefreshIfRunning([run], []);
  } catch (error) {
    els.caseRunList.innerHTML = `<p class="step">本次执行加载失败：${escapeHtml(error.message)}</p>`;
  }
}

function scheduleRefreshIfRunning(runs, automationRuns) {
  const hasActiveRun = [...runs, ...automationRuns].some((run) => ["queued", "running"].includes(run.status));
  const hasActiveRecording = latestRecordings.some((recording) => recording.status === "recording");
  if (!hasActiveRun && !hasActiveRecording) {
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
    return;
  }
  if (refreshTimer) {
    return;
  }
  refreshTimer = setTimeout(async () => {
    refreshTimer = null;
    await refresh();
  }, 3000);
}

els.navItems.forEach((item) => {
  item.addEventListener("click", () => {
    const viewName = item.dataset.viewTarget;
    switchView(viewName);
    window.history.replaceState(null, "", `#${viewName}`);
  });
});

els.investigationList?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-investigation-id]");
  if (!button) return;
  activeInvestigationId = button.dataset.investigationId;
  renderInvestigations(latestInvestigations);
});

els.createInvestigationBtn?.addEventListener("click", async () => {
  const goal = window.prompt("请输入调查目标");
  if (!goal?.trim()) return;
  try {
    await getJson("/api/agent-investigations", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: "default", goal: goal.trim(), scope: {}, budget: {} }),
    });
    window.alert("调查请求已受理；状态会在 Agent 报告事件返回后出现。");
    await refresh();
  } catch (error) {
    window.alert(error.message || String(error));
  }
});

els.investigationDetail?.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-investigation-action]");
  if (!button || !activeInvestigationId) return;
  const current = latestInvestigations.find((item) => item.investigation_id === activeInvestigationId);
  if (!current) return;
  const action = button.dataset.investigationAction;
  const endpoint = action === "input" ? "inputs" : action;
  const path = `/api/agent-investigations/${encodeURIComponent(activeInvestigationId)}/${endpoint}`;
  let payload = { project_id: current.project_id || "default" };
  if (action === "input") {
    const content = window.prompt("请输入新增背景、决定或证据说明");
    if (!content?.trim()) return;
    payload = { ...payload, expected_revision: Number(current.revision), kind: "context", content: content.trim() };
  } else if (action === "reopen") {
    const goal = window.prompt("请输入重新调查目标（可留空沿用原目标）", "");
    if (goal === null) return;
    payload = { ...payload, goal: goal.trim() || null, budget: {} };
  } else if (!window.confirm("确认停止继续调查？外部运行可能仍需时间完成清理。")) {
    return;
  }
  try {
    await getJson(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    window.alert("操作已受理。");
    await refresh();
  } catch (error) {
    window.alert(error.message || String(error));
  }
});

window.addEventListener("hashchange", () => {
  const { viewName, params } = parseViewHash();
  if (viewName === "execution") {
    activeExecutionRunId = params.get("run") || activeExecutionRunId;
    renderExecutionRunSelection();
  }
  if (viewMeta[viewName] || ["agent", "test-design"].includes(viewName)) switchView(viewName);
  if (viewName === "test-generation") setGenerationStage(params.get("stage"), false);
});

els.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.form);
  const payload = Object.fromEntries(form.entries());
  await getJson("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  await refresh();
});

els.runPlatformInput?.addEventListener("change", () => {
  const platform = els.runPlatformInput.value;
  if (platform === "windows_client") {
    els.deviceIdInput.value = "local-windows-client";
  } else if (platform === "windows_server") {
    els.deviceIdInput.value = "local-windows-server";
  } else if (els.deviceIdInput.value.startsWith("local-windows-")) {
    els.deviceIdInput.value = selectedDeviceId || "demo-device-001";
  }
});

els.caseList.addEventListener("click", async (event) => {
  const addButton = event.target.closest("[data-add-case-batch]");
  const runButton = event.target.closest("[data-run-case]");
  const detailButton = event.target.closest("[data-open-case]");

  if (addButton) {
    addCaseToBatch(addButton.dataset.addCaseBatch);
    return;
  }

  if (detailButton) {
    await openCaseDetail(detailButton.dataset.openCase);
    return;
  }

  if (!runButton) {
    return;
  }
  runButton.disabled = true;
  const previousText = runButton.textContent;
  runButton.textContent = "运行中";
  const targetPlatform = canonicalExecutionPlatform(runButton.dataset.platform || "android");
  const targetDeviceId = deviceIdForPlatform(targetPlatform);
  if (targetPlatform === "android" && (!targetDeviceId || targetDeviceId.startsWith("demo-"))) {
    alert("Android 真机跑测需要在线的真实 ADB 设备，请连接设备并刷新设备列表后重试。");
    runButton.disabled = false;
    runButton.textContent = previousText;
    return;
  }
  const installPolicy = targetPlatform === "android" ? els.caseInstallPolicySelect.value : "never";
  if (installPolicy === "replace" && !confirm("将覆盖安装 Android APK，手机可能弹出 USB 安装确认。确定继续吗？")) {
    runButton.disabled = false;
    runButton.textContent = previousText;
    return;
  }
  try {
    const selectedCase = latestTestCases.find((testCase) => testCase.id === runButton.dataset.runCase);
    const runPayload = {
      device_id: targetDeviceId,
      target_platform: targetPlatform,
      performance_tool: isMinimalWorldCase(selectedCase) ? "none" : els.casePerfToolSelect.value,
    };
    if (targetPlatform === "android") {
      runPayload.package_name = els.packageInput.value;
      runPayload.install_policy = installPolicy;
    }
    const createdRun = await getJson(`/api/test-cases/${runButton.dataset.runCase}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(runPayload),
    });
    rememberCurrentCaseRun(createdRun.id);
    renderCurrentCaseRun(createdRun);
    await refresh();
  } catch (error) {
    alert(`启动失败：${error.message}`);
  } finally {
    runButton.disabled = false;
    runButton.textContent = previousText;
  }
});

function updateRunBatchDevice() {
  if (!els.runBatchPlatform || !els.runBatchDevice) return;
  const platform = els.runBatchPlatform.value;
  els.runBatchDevice.disabled = platform !== "android";
  els.runBatchDevice.value = platform === "android"
    ? (selectedDeviceId || els.runBatchDevice.value || "demo-device-001")
    : "local-windows";
  if (els.runBatchInstallPolicyField) els.runBatchInstallPolicyField.hidden = platform !== "android";
  renderRunBatchComposer();
}

els.runBatchPlatform?.addEventListener("change", updateRunBatchDevice);

els.runBatchCaseList?.addEventListener("click", (event) => {
  const itemElement = event.target.closest("[data-batch-case]");
  if (!itemElement) return;
  const caseId = itemElement.dataset.batchCase;
  if (event.target.closest("[data-batch-remove]")) {
    selectedBatchCases = selectedBatchCases.filter((item) => item.case_id !== caseId);
    renderRunBatchComposer();
    renderCases(latestTestCases);
    return;
  }
  const moveButton = event.target.closest("[data-batch-move]");
  if (moveButton) moveBatchCase(caseId, moveButton.dataset.batchMove === "up" ? -1 : 1);
});

els.runBatchCaseList?.addEventListener("input", (event) => {
  const input = event.target.closest("[data-batch-field]");
  const itemElement = event.target.closest("[data-batch-case]");
  if (!input || !itemElement) return;
  const selection = selectedBatchCases.find((item) => item.case_id === itemElement.dataset.batchCase);
  if (selection) selection[input.dataset.batchField] = input.value;
});

els.runBatchCaseList?.addEventListener("dragstart", (event) => {
  const item = event.target.closest("[data-batch-case]");
  if (!item) return;
  draggedBatchCaseId = item.dataset.batchCase;
  event.dataTransfer.effectAllowed = "move";
});

els.runBatchCaseList?.addEventListener("dragover", (event) => event.preventDefault());
els.runBatchCaseList?.addEventListener("drop", (event) => {
  event.preventDefault();
  const target = event.target.closest("[data-batch-case]");
  if (!target || !draggedBatchCaseId || target.dataset.batchCase === draggedBatchCaseId) return;
  const from = selectedBatchCases.findIndex((item) => item.case_id === draggedBatchCaseId);
  const to = selectedBatchCases.findIndex((item) => item.case_id === target.dataset.batchCase);
  const [moved] = selectedBatchCases.splice(from, 1);
  selectedBatchCases.splice(to, 0, moved);
  draggedBatchCaseId = "";
  renderRunBatchComposer();
});

els.runBatchClearBtn?.addEventListener("click", () => {
  selectedBatchCases = [];
  els.runBatchPreview.textContent = "选择 Case 后可预览最终顺序、固定地图和预计生成的原子 Run 数量。";
  renderRunBatchComposer();
  renderCases(latestTestCases);
});

els.runBatchPreviewBtn?.addEventListener("click", async () => {
  if (!selectedBatchCases.length) {
    alert("请先从用例库选择至少一条 ready Case。");
    return;
  }
  els.runBatchPreviewBtn.disabled = true;
  try {
    const preview = await getJson("/api/test-run-batches/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(runBatchPayload(false)),
    });
    renderRunBatchPreview(preview);
  } catch (error) {
    els.runBatchPreview.innerHTML = `<strong>配置无效</strong><span>${escapeHtml(error.message)}</span>`;
  } finally {
    els.runBatchPreviewBtn.disabled = false;
  }
});

els.runBatchForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!selectedBatchCases.length) {
    alert("请先从用例库选择至少一条 ready Case。");
    return;
  }
  const submit = event.submitter;
  if (submit) submit.disabled = true;
  try {
    const created = await getJson("/api/test-run-batches", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(runBatchPayload(true)),
    });
    els.runBatchPreview.innerHTML = `<strong>批次已创建</strong><span>${escapeHtml(created.name)} · ${escapeHtml(created.id)}</span>`;
    await refresh();
  } catch (error) {
    els.runBatchPreview.innerHTML = `<strong>创建失败</strong><span>${escapeHtml(error.message)}</span>`;
  } finally {
    if (submit) submit.disabled = false;
  }
});

els.runBatchHistory?.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-cancel-run-batch]");
  if (!button || !confirm("确定取消这个跑测批次及其当前执行用例吗？")) return;
  button.disabled = true;
  await getJson(`/api/test-run-batches/${encodeURIComponent(button.dataset.cancelRunBatch)}/cancel`, { method: "POST" });
  await refresh();
});

document.addEventListener("click", async (event) => {
  if (event.target.closest("[data-close-case-detail]")) {
    closeCaseDetailDrawer();
    return;
  }

  const deleteButton = event.target.closest("[data-delete-case-detail]");
  if (!deleteButton) {
    return;
  }
  const caseId = deleteButton.dataset.deleteCaseDetail;
  if (!confirm("确定删除这个测试用例及其执行记录吗？")) {
    return;
  }
  deleteButton.disabled = true;
  deleteButton.textContent = "删除中";
  try {
    await getJson(`/api/test-cases/${encodeURIComponent(caseId)}`, { method: "DELETE" });
    closeCaseDetailDrawer();
    caseRunPage = 1;
    await refresh();
  } catch (error) {
    alert(`删除失败：${error.message}`);
    deleteButton.disabled = false;
    deleteButton.textContent = "删除用例";
  }
});

document.addEventListener("submit", async (event) => {
  if (event.target.id !== "caseDetailForm") {
    return;
  }
  event.preventDefault();
  const form = new FormData(event.target);
  const caseId = form.get("id");
  const targetPlatforms = form.getAll("target_platforms");
  if (!targetPlatforms.length) {
    alert("至少保留一个支持平台。");
    return;
  }
  const submitButton = event.target.querySelector('button[type="submit"]');
  submitButton.disabled = true;
  submitButton.textContent = "保存中";
  try {
    await getJson(`/api/test-cases/${encodeURIComponent(caseId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: form.get("name"),
        description: form.get("description"),
        category_id: form.get("category_id"),
        status: form.get("status"),
        target_platforms: targetPlatforms,
        map_name: form.get("map_name"),
        tags: splitCsv(form.get("tags")),
      }),
    });
    await Promise.all(
      targetPlatforms.map((platform) =>
        getJson(`/api/test-cases/${encodeURIComponent(caseId)}/execution-configs/${encodeURIComponent(platform)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ map_name: form.get("map_name") }),
        }),
      ),
    );
    await refresh();
    await openCaseDetail(caseId);
  } catch (error) {
    alert(`保存失败：${error.message}`);
  } finally {
    submitButton.disabled = false;
    submitButton.textContent = "保存修改";
  }
});

els.caseRunList.addEventListener("click", async (event) => {
  const executionButton = event.target.closest("[data-view-execution-run]");
  const traceButton = event.target.closest("[data-open-trace]");
  const artifactButton = event.target.closest("[data-open-artifact]");
  const reportButton = event.target.closest("[data-open-run-report]");
  const deleteButton = event.target.closest("[data-delete-run]");
  const baselineButton = event.target.closest("[data-promote-baseline]");
  const pageButton = event.target.closest("[data-page-action]");

  if (executionButton) {
    navigateToExecutionRun(executionButton.dataset.viewExecutionRun);
    return;
  }

  if (reportButton) {
    await openRunReport(reportButton.dataset.openRunReport);
    return;
  }
  if (baselineButton) {
    try {
      await getJson(`/api/test-case-runs/${encodeURIComponent(baselineButton.dataset.promoteBaseline)}/performance-baseline`, {
        method: "POST",
      });
      baselineButton.textContent = "已设为基线";
      baselineButton.disabled = true;
    } catch (error) {
      alert(error.message);
    }
    return;
  }

  if (traceButton) {
    await openTrace(traceButton.dataset.openTrace, traceButton);
    return;
  }

  if (artifactButton) {
    await openArtifact(artifactButton.dataset.openArtifact, artifactButton);
    return;
  }

  if (deleteButton) {
    if (!confirm("确定删除这条执行记录吗？关联的 Trace、CSV 和报告文件也会一起删除。")) {
      return;
    }
    deleteButton.disabled = true;
    deleteButton.textContent = "删除中";
    await getJson(`/api/test-case-runs/${deleteButton.dataset.deleteRun}`, { method: "DELETE" });
    deleteButton.closest(".run")?.remove();
    loadCaseRuns();
    return;
  }

  if (pageButton) {
    caseRunPage += pageButton.dataset.pageAction === "next" ? 1 : -1;
    caseRunPage = Math.max(1, caseRunPage);
    await loadCaseRuns();
  }
});

els.caseMatrixRunBtn?.addEventListener("click", async () => {
  const runnableCases = latestTestCases.filter(
    (testCase) => testCase.status === "ready" && caseMatchesFilters(testCase),
  );
  if (!runnableCases.length) {
    alert("当前没有可运行的测试用例。");
    return;
  }
  if (!confirm(`将为 ${runnableCases.length} 个可运行用例创建矩阵任务，确定继续吗？`)) {
    return;
  }
  els.caseMatrixRunBtn.disabled = true;
  els.caseMatrixRunBtn.textContent = "创建中";
  try {
    for (const testCase of runnableCases) {
      const targetPlatforms = activeCasePlatform === "all"
        ? (testCase.target_platforms?.length ? testCase.target_platforms : ["android"])
        : (testCase.target_platforms || []).filter((platform) => platformMatches(platform, activeCasePlatform));
      const includesAndroid = targetPlatforms.includes("android");
      const matrixPayload = {
        device_ids: includesAndroid ? [selectedDeviceId || els.deviceIdInput.value || "demo-device-001"] : [],
        target_platforms: targetPlatforms,
        map_names: testCase.map_name ? [testCase.map_name] : [],
        performance_tool: isMinimalWorldCase(testCase) ? "none" : els.casePerfToolSelect.value,
      };
      if (includesAndroid) {
        matrixPayload.package_name = els.packageInput.value;
        matrixPayload.install_policy = els.caseInstallPolicySelect.value;
      }
      const createdRuns = await getJson(`/api/test-cases/${testCase.id}/matrix-runs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(matrixPayload),
      });
      const latestCreatedRun = Array.isArray(createdRuns) ? createdRuns.at(-1) : createdRuns?.items?.at(-1);
      if (latestCreatedRun?.id) rememberCurrentCaseRun(latestCreatedRun.id);
    }
    caseRunPage = 1;
    await refresh();
  } finally {
    els.caseMatrixRunBtn.disabled = false;
    els.caseMatrixRunBtn.textContent = "运行全部矩阵";
  }
});

els.automationRuns.addEventListener("click", async (event) => {
  const traceButton = event.target.closest("[data-open-trace]");
  if (!traceButton) {
    return;
  }
  await openTrace(traceButton.dataset.openTrace, traceButton);
});

els.automationForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.automationForm);
  const target = targets.find((item) => item.id === form.get("target_id"));
  await getJson("/api/automation/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      suite_id: form.get("suite_id"),
      target_id: form.get("target_id"),
      device_id: target && target.kind !== "android" ? deviceIdForPlatform(target.kind) : form.get("device_id"),
      execute: form.get("execute") === "on",
      run_test: form.get("run_test") || undefined,
      performance_tool: form.get("performance_tool") || "csv_profiler",
    }),
  });
  await refresh();
});

els.validateFilterBtn?.addEventListener("click", async () => {
  const runTest = els.runTestInput.value || "Project";
  els.validateFilterBtn.disabled = true;
  els.filterValidationResult.textContent = "正在校验 RunTest...";
  try {
    const result = await getJson(`/api/automation/validate-filter?run_test=${encodeURIComponent(runTest)}`);
    const matches = (result.matches || []).slice(0, 3).map((item) => item.text || item).join("；");
    els.filterValidationResult.innerHTML = `
      <strong>${result.matched ? "校验通过" : "未匹配到过滤器"}</strong>
      <div>${escapeHtml(result.message || result.status || "")}</div>
      ${matches ? `<div>匹配项：${escapeHtml(matches)}</div>` : ""}
    `;
  } catch (error) {
    els.filterValidationResult.textContent = `校验失败：${error.message}`;
  } finally {
    els.validateFilterBtn.disabled = false;
  }
});

function splitCsv(value) {
  return String(value || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseEditorDataLayerSets(value) {
  return String(value || "baseline")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const separator = line.indexOf(":");
      const name = (separator >= 0 ? line.slice(0, separator) : line).trim();
      const assignments = separator >= 0 ? line.slice(separator + 1) : "";
      const layers = assignments
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean)
        .map((item) => {
          const [layerName, rawState = "activated"] = item.split("=").map((part) => part.trim());
          return { name: layerName, state: rawState.toLowerCase() };
        });
      return { name, layers };
    });
}

els.matrixForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.matrixForm);
  await getJson("/api/automation/matrix-runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      suite_id: els.suiteSelect.value,
      target_ids: splitCsv(form.get("target_ids")),
      device_ids: splitCsv(form.get("device_ids")),
      execute: false,
      run_tests: splitCsv(form.get("run_tests")),
      map_names: splitCsv(form.get("map_names")),
      performance_tool: els.automationPerfToolSelect?.value || "csv_profiler",
    }),
  });
  await refresh();
});

els.sceneLayerForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.sceneLayerForm);
  const resolution = String(form.get("resolution") || "1920x1080").toLowerCase().split("x");
  els.sceneLayerStart.disabled = true;
  els.sceneLayerSubmitState.textContent = "正在创建三个 Development Client 分层回放…";
  try {
    const caseId = String(form.get("case_id") || "");
    if (!caseId) throw new Error("请先选择一个 Windows 录制测试用例");
    const matrixId = crypto.randomUUID();
    const layerNames = ["DL_Perf_Base", "DL_Perf_Cubes", "DL_Perf_FX"];
    const createdRuns = [];
    for (const variant of SCENE_LAYER_VARIANTS) {
      const run = await getJson(`/api/test-cases/${encodeURIComponent(caseId)}/runs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          device_id: "local-windows-client",
          target_platform: "windows_client",
          performance_tool: "unreal_insights",
          execution_mode: "replay_bridge",
          scene_layer_experiment: {
            matrix_id: matrixId,
            variant: variant.id,
            map_name: form.get("map_name") || SCENE_LAYER_MAP,
            data_layers: layerNames.map((name, index) => ({ name, state: variant.states[index] })),
            rhi: form.get("rhi") || "dx12",
            scalability: form.get("scalability") || "epic",
            resolution_x: Number(resolution[0] || 1920),
            resolution_y: Number(resolution[1] || 1080),
            screen_percentage: Number(form.get("screen_percentage") || 100),
            warmup_seconds: Number(form.get("warmup_seconds") || 15),
          },
        }),
      });
      createdRuns.push(run);
    }
    activeSceneLayerMatrixId = matrixId;
    if (activeSceneLayerMatrixId) localStorage.setItem("lyra.sceneLayerMatrixId", activeSceneLayerMatrixId);
    latestCaseRuns = [...latestCaseRuns, ...createdRuns];
    renderSceneLayerResults(latestCaseRuns);
    els.sceneLayerSubmitState.textContent = "三个 Client 回放已按队列提交；页面会自动刷新执行进度。";
    await refresh();
  } catch (error) {
    els.sceneLayerSubmitState.textContent = `创建失败：${error.message}`;
  } finally {
    els.sceneLayerStart.disabled = false;
  }
});

els.editorMatrixForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.editorMatrixForm);
  const resolution = String(form.get("resolution") || "1920x1080").toLowerCase().split("x");
  await getJson("/api/automation/editor-matrix-runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      execute: form.get("execute") === "on",
      map_name: form.get("map_name") || undefined,
      performance_tool: form.get("performance_tool") || "csv_profiler",
      rhis: splitCsv(form.get("rhis")),
      scalability_levels: splitCsv(form.get("scalability_levels")),
      data_layer_sets: parseEditorDataLayerSets(form.get("data_layer_sets")),
      resolution_x: Number(resolution[0] || 1920),
      resolution_y: Number(resolution[1] || 1080),
      screen_percentage: Number(form.get("screen_percentage") || 100),
      warmup_seconds: Number(form.get("warmup_seconds") || 15),
      sample_seconds: Number(form.get("sample_seconds") || 45),
      repeat_count: Number(form.get("repeat_count") || 3),
    }),
  });
  await refresh();
});

els.buildGraphForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.buildGraphForm);
  await getJson("/api/buildgraph/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      target_id: form.get("target_id"),
      device_id: els.buildGraphDeviceInput?.value || els.automationDeviceInput.value,
      execute: form.get("execute") === "on",
      run_test: form.get("run_test") || "Project",
      map_name: form.get("map_name") || undefined,
    }),
  });
  await refresh();
});

els.recordingForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(els.recordingForm);
  els.startRecordingBtn.disabled = true;
  els.recordingState.textContent = "正在打开游戏";
  try {
    const rawBotCount = String(form.get("bot_count") ?? "").trim();
    const recording = await getJson("/api/recordings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: form.get("name"),
        description: form.get("description"),
        map_name: form.get("map_name"),
        profile: "lyra_gameplay",
        launch_game: true,
        bot_count: rawBotCount === "" ? null : Number(rawBotCount),
      }),
    });
    activeRecordingId = recording.id;
    await refresh();
  } catch (error) {
    els.recordingState.textContent = `启动失败：${error.message}`;
    els.startRecordingBtn.disabled = false;
  }
});

els.recordingLibrary.addEventListener("click", async (event) => {
  const selectButton = event.target.closest("[data-select-recording]");
  if (selectButton) {
    selectedRecordingId = selectButton.dataset.selectRecording;
    renderRecordings(latestRecordings);
    return;
  }
  const editButton = event.target.closest("[data-edit-timeline]");
  const preflightButton = event.target.closest("[data-preflight-recording]");
  const deleteButton = event.target.closest("[data-delete-recording]");
  if (deleteButton) {
    const name = deleteButton.dataset.recordingName || "这个录制";
    if (!confirm(`确定删除“${name}”吗？对应测试用例和执行记录也会一起删除。`)) return;
    deleteButton.disabled = true;
    try {
      await getJson(`/api/recordings/${deleteButton.dataset.deleteRecording}`, { method: "DELETE" });
      if (activeTimelineRecordingId === deleteButton.dataset.deleteRecording) {
        els.timelineEditor.hidden = true;
        activeTimelineRecordingId = "";
        activeTimelineActions = [];
      }
      await refresh();
    } catch (error) {
      alert(`删除失败：${error.message}`);
      deleteButton.disabled = false;
    }
    return;
  }
  if (preflightButton) {
    preflightButton.disabled = true;
    try {
      const platform = preflightButton.dataset.platform;
      const result = await getJson(`/api/recordings/${preflightButton.dataset.preflightRecording}/preflight`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_platform: platform,
          device_id: platform === "android" ? selectedDeviceId || els.deviceIdInput.value : undefined,
          package_name: els.packageInput.value,
        }),
      });
      const lines = [
        result.executable ? "预检通过" : "预检未通过",
        ...result.blockers.map((item) => `阻塞：${item}`),
        ...result.warnings.map((item) => `提醒：${item}`),
      ];
      alert(lines.join("\n"));
    } catch (error) {
      alert(`预检失败：${error.message}`);
    } finally {
      preflightButton.disabled = false;
    }
    return;
  }
  if (!editButton) {
    return;
  }
  editButton.disabled = true;
  try {
    await openTimelineEditor(editButton.dataset.editTimeline);
  } catch (error) {
    alert(`时间轴加载失败：${error.message}`);
  } finally {
    editButton.disabled = false;
  }
});

els.timelineRows.addEventListener("click", (event) => {
  const deleteButton = event.target.closest("[data-delete-timeline-action]");
  if (!deleteButton) {
    return;
  }
  activeTimelineActions.splice(Number(deleteButton.dataset.deleteTimelineAction), 1);
  renderTimelineRows();
});

els.closeTimelineBtn.addEventListener("click", () => {
  els.timelineEditor.hidden = true;
  activeTimelineRecordingId = "";
  activeTimelineActions = [];
});

els.addWaitActionBtn.addEventListener("click", () => {
  try {
    activeTimelineActions = collectTimelineActions();
  } catch (error) {
    alert(error.message);
    return;
  }
  const atMs = activeTimelineActions.reduce(
    (latest, action) => Math.max(latest, Number(action.at_ms || 0) + Number(action.duration_ms || 0)),
    0,
  );
  activeTimelineActions.push({ at_ms: atMs, type: "wait", duration_ms: 1000, notes: "等待游戏状态稳定" });
  renderTimelineRows();
});

els.addCheckpointActionBtn.addEventListener("click", () => {
  try {
    activeTimelineActions = collectTimelineActions();
  } catch (error) {
    alert(error.message);
    return;
  }
  const atMs = activeTimelineActions.reduce((latest, action) => Math.max(latest, Number(action.at_ms || 0)), 0);
  activeTimelineActions.push({
    at_ms: atMs,
    type: "checkpoint",
    name: `checkpoint_${activeTimelineActions.length + 1}`,
    condition: "game_ready",
    expected: true,
    timeout_ms: 30000,
    poll_interval_ms: 200,
    capture_screenshot: true,
    visual_inspection: {
      enabled: false,
      required: false,
      detector: "rules_and_baseline",
      stability_mode: "full_frame",
      stability_timeout_ms: 3000,
      stable_pairs_required: 2,
      scene_version: "",
    },
  });
  renderTimelineRows();
});

els.saveTimelineBtn.addEventListener("click", async () => {
  if (!activeTimelineRecordingId) {
    return;
  }
  try {
    const actions = collectTimelineActions();
    const recording = await getJson(`/api/recordings/${activeTimelineRecordingId}/timeline`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actions }),
    });
    activeTimelineActions = recording.actions || [];
    renderTimelineRows();
    await refresh();
  } catch (error) {
    alert(`保存失败：${error.message}`);
  }
});

els.recompileTimelineBtn.addEventListener("click", async () => {
  if (!activeTimelineRecordingId || !confirm("重新编译会覆盖当前时间轴编辑，确定继续吗？")) {
    return;
  }
  try {
    const recording = await getJson(`/api/recordings/${activeTimelineRecordingId}/recompile`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: "lyra_gameplay" }),
    });
    activeTimelineActions = recording.actions || [];
    els.timelineWarnings.innerHTML = recording.conversion_warnings?.length
      ? recording.conversion_warnings.map(escapeHtml).join("<br>")
      : "全部原始事件均已转换。";
    renderTimelineRows();
    await refresh();
  } catch (error) {
    alert(`重新编译失败：${error.message}`);
  }
});

applyAgentLlmConfig(loadAgentLlmConfig());
applyTestDesignLlmConfig(loadAgentLlmConfig());
initializeGenerationWorkspace();

els.testDesignProviderInput?.addEventListener("change", () => {
  const preset = AGENT_LLM_PROVIDER_PRESETS[els.testDesignProviderInput.value] || AGENT_LLM_PROVIDER_PRESETS.qwen;
  els.testDesignModelInput.value = preset.model;
  if (els.testDesignProviderInput.value !== "compatible") els.testDesignBaseUrlInput.value = preset.base_url;
});

els.testDesignForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const gameScope = {
    game_id: els.testDesignGameIdInput.value.trim(),
    version: els.testDesignGameVersionInput.value.trim(),
    mode: els.testDesignGameModeInput.value.trim(),
  };
  const ruleText = els.testDesignRulesInput.value.trim();
  const ruleSource = els.testDesignRuleSourceInput.value.trim();
  if (ruleText && (!gameScope.game_id || !gameScope.version || !ruleSource || !els.testDesignRulesConfirmedInput.checked)) {
    alert("请填写游戏、版本及规则来源，并确认补充规则适用于本次测试。");
    return;
  }
  const ruleDocuments = ruleText ? ruleText.split(/\n\s*\n/).filter((text) => text.trim()).map((text, index) => ({
    rule_id: `request-rule-${index + 1}`, rule_key: `request-rule-${index + 1}`,
    title: `补充规则 ${index + 1}`, text: text.trim(), source: ruleSource, revision: ruleSource,
    game_id: gameScope.game_id, versions: [gameScope.version], modes: [gameScope.mode || "*"],
    status: "approved", source_kind: "product_rule",
  })) : [];
  const llm = persistAgentLlmConfig();
  if (!llm.api_key) {
    alert("请配置测试用例生成使用的 LLM API Key。");
    els.testDesignApiKeyInput.focus();
    return;
  }
  const strategy = els.testDesignForm.querySelector('[name="test_design_strategy"]:checked')?.value || "single";
  els.testDesignGenerateBtn.disabled = true;
  els.testDesignGenerateBtn.textContent = "正在创建";
  els.testDesignResults.innerHTML = "";
  els.testDesignConfirmations.innerHTML = "";
  els.testDesignProgress.innerHTML = '<p class="step">正在创建用例生成任务...</p>';
  saveAgentLlmConfig(llm);
  try {
    els.testDesignProgress.innerHTML = '<p class="step">正在检测模型连接与配置...</p>';
    await getJson("/api/test-design/llm/preflight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(llm),
    });
    const job = await getJson("/api/test-design/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: els.testDesignTitleInput.value,
        content: els.testDesignContentInput.value,
        game_scope: gameScope,
        game_rule_documents: ruleDocuments,
        source_type: "text",
        target_platforms: els.testDesignPlatformInput.value.split(",").map((item) => item.trim()).filter(Boolean),
        generation_policy: {
          input_mode: els.testDesignForm.querySelector('[name="generation_input_mode"]:checked')?.value || "quick",
          strategy,
          max_concurrency: Number(els.testDesignConcurrencyInput.value || 3),
          max_attempts_per_stage: 2,
          enable_independent_review: Boolean(els.testDesignReviewerInput.checked),
          enable_specialist_generators: true,
          enable_second_candidate: false,
          token_budget: Number(els.testDesignTokenBudgetInput.value || 200000),
          max_duration_seconds: Number(els.testDesignDurationInput.value || 3600),
          fail_fast: false,
          stage_models: {},
        },
        llm,
      }),
    });
    activeTestDesignJobId = job.id;
    void loadGenerationHistory();
    renderTestDesignJob(job);
    await pollTestDesignJob(job.id);
  } catch (error) {
    els.testDesignProgress.innerHTML = `<p class="agent-validation-errors">创建失败：${escapeHtml(error.message)}</p>`;
    els.testDesignGenerateBtn.disabled = false;
    els.testDesignGenerateBtn.textContent = "生成测试用例";
  }
});

els.testDesignConfirmations?.addEventListener("submit", async (event) => {
  if (event.target.id !== "testDesignConfirmationForm" || !activeTestDesignJobId) return;
  event.preventDefault();
  const form = new FormData(event.target);
  const answers = Array.from(form.entries()).map(([question_id, answer]) => ({ question_id, answer: String(answer).trim() }));
  const submit = event.target.querySelector('[type="submit"]');
  submit.disabled = true;
  try {
    const job = await getJson(`/api/test-design/jobs/${encodeURIComponent(activeTestDesignJobId)}/confirmations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers, llm: readTestDesignLlmConfig() }),
    });
    renderTestDesignJob(job);
    await pollTestDesignJob(activeTestDesignJobId);
  } catch (error) {
    alert(`需求确认提交失败：${error.message}`);
    submit.disabled = false;
  }
});

els.testDesignResults?.addEventListener("click", async (event) => {
  const editButton = event.target.closest("[data-edit-design-case]");
  if (editButton) { openGenerationCaseEditor(editButton.dataset.editDesignCase); return; }
  const batchButton = event.target.closest("[data-test-design-batch]");
  const automationButton = event.target.closest("[data-create-design-automation]");
  if (batchButton) {
    const caseIds = Array.from(els.testDesignResults.querySelectorAll("[data-test-design-case-select]:checked")).map((item) => item.value);
    if (!caseIds.length) {
      alert("请先选择至少一条测试用例。");
      return;
    }
    const hasReviewError = batchButton.dataset.testDesignBatch === "approve" && latestTestDesignReviewIssues.some(
      (issue) => issue.severity === "error" && (!issue.case_id || caseIds.includes(issue.case_id)),
    );
    const comment = hasReviewError ? window.prompt("选中用例存在独立审查错误。请先修复，或填写人工覆盖理由：", "") : "";
    if (hasReviewError && !comment?.trim()) return;
    batchButton.disabled = true;
    try {
      await getJson("/api/test-design/cases/batch-review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ case_ids: caseIds, decision: batchButton.dataset.testDesignBatch, comment: comment || "" }),
      });
      const job = await getJson(`/api/test-design/jobs/${encodeURIComponent(activeTestDesignJobId)}`);
      renderTestDesignJob(job);
      await loadTestDesignResults(activeTestDesignJobId, job);
    } catch (error) {
      alert(`批量评审失败：${error.message}`);
    } finally {
      batchButton.disabled = false;
    }
    return;
  }
  if (automationButton) {
    automationButton.disabled = true;
    automationButton.textContent = "正在创建";
    try {
      const response = await getJson(`/api/test-design/cases/${encodeURIComponent(automationButton.dataset.createDesignAutomation)}/create-automation-task`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ llm: readTestDesignLlmConfig() }),
      });
      renderAgentTask(response);
      switchView("test-generation");
      setGenerationStage("automation");
      watchGenerationTask(response);
      void loadGenerationHistory();
    } catch (error) {
      alert(`Lyra TestSpec 创建失败：${error.message}`);
      automationButton.disabled = false;
      automationButton.textContent = "创建 Lyra TestSpec";
    }
  }
});

els.testDesignProgress?.addEventListener("click", async (event) => {
  const retryButton = event.target.closest("[data-test-design-retry]");
  if (!retryButton) return;
  retryButton.disabled = true;
  try {
    await getJson(`/api/test-design/jobs/${encodeURIComponent(retryButton.dataset.testDesignRetry)}/retry-partial`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ llm: readTestDesignLlmConfig() }),
    });
    await pollTestDesignJob(retryButton.dataset.testDesignRetry);
  } catch (error) {
    alert(`局部重试失败：${error.message}`);
    retryButton.disabled = false;
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !document.querySelector("#agentProgressModal")?.hidden) {
    closeAgentProgressModal();
  }
});

els.agentTaskDetail.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-agent-action]");
  if (!button || !lastAgentTask) {
    return;
  }
  const action = button.dataset.agentAction;
  const taskId = lastAgentTask.id;
  button.disabled = true;
  try {
    if (action === "approve-testspec") {
      button.textContent = "生成中";
      beginAgentCodeProgress(lastAgentTask, "测试规格已确认，正在规划 CQTest 实现。");
      const response = await getJson(`/api/agent/tasks/${taskId}/approve-testspec`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ testspec: collectReviewedTestSpec(), review_comments: [], llm: persistAgentLlmConfig() }),
      });
      agentProgressRequestToken += 1;
      stopAgentProgressPolling();
      renderAgentTask(response);
      watchGenerationTask(response);
      renderAgentProgress(response);
      return;
    }
    if (action === "regenerate-testspec") {
      const feedback = document.querySelector("#testspecFeedbackInput")?.value.trim() || "";
      const response = await getJson(`/api/agent/tasks/${taskId}/regenerate-testspec`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_feedback: feedback, testspec: collectReviewedTestSpec(), llm: persistAgentLlmConfig() }),
      });
      renderAgentTask(response);
      watchGenerationTask(response);
      return;
    }
    if (action === "regenerate-patch") {
      const feedback = document.querySelector("#patchFeedbackInput")?.value.trim() || "";
      button.textContent = "生成中";
      beginAgentCodeProgress(lastAgentTask, "正在根据审查反馈重新生成 CQTest 代码。");
      const response = await getJson(`/api/agent/tasks/${taskId}/regenerate-patch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_feedback: feedback, llm: persistAgentLlmConfig() }),
      });
      agentProgressRequestToken += 1;
      stopAgentProgressPolling();
      renderAgentTask(response);
      watchGenerationTask(response);
      renderAgentProgress(response);
      return;
    }
    if (action === "approve-patch") {
      const executeBuild = Boolean(document.querySelector("#agentExecuteBuildInput")?.checked);
      const executeTest = Boolean(document.querySelector("#agentExecuteTestInput")?.checked);
      const response = await getJson(`/api/agent/tasks/${taskId}/approve-patch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ execute_build: executeBuild, execute_test: executeTest, review_comments: [], llm: persistAgentLlmConfig() }),
      });
      renderAgentTask(response);
      watchGenerationTask(response);
      await loadAgentDrafts();
      return;
    }
    if (action === "cancel-task") {
      const response = await getJson(`/api/agent/tasks/${taskId}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      renderAgentTask(response);
      watchGenerationTask(response);
    }
  } catch (error) {
    if (["approve-testspec", "regenerate-patch"].includes(action)) {
      agentProgressRequestToken += 1;
      stopAgentProgressPolling();
      renderAgentProgress(null, `测试代码生成失败：${error.message}`);
    }
    alert(`生成任务操作失败：${error.message}`);
    button.disabled = false;
  }
});

els.agentDraftList.addEventListener("click", async (event) => {
  const promoteButton = event.target.closest("[data-promote-draft]");
  if (!promoteButton) {
    return;
  }
  if (!confirm("确认把这个生成草稿写入正式测试用例吗？")) {
    return;
  }
  promoteButton.disabled = true;
  promoteButton.textContent = "入库中";
  try {
    await getJson(`/api/agent/case-drafts/${promoteButton.dataset.promoteDraft}/promote`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });
    await loadAgentDrafts();
    await refresh();
    switchView("cases");
  } catch (error) {
    promoteButton.disabled = false;
    promoteButton.textContent = "确认入库";
    alert(`草稿入库失败：${error.message}`);
  }
});

els.stopRecordingBtn.addEventListener("click", async () => {
  if (!activeRecordingId) {
    return;
  }
  const active = latestRecordings.find((recording) => recording.id === activeRecordingId);
  const isCancellingStartup = Boolean(active && !active.game_recorder_ready);
  els.stopRecordingBtn.disabled = true;
  els.recordingState.textContent = isCancellingStartup ? "正在取消启动" : "正在保存用例";
  try {
    const savedRecording = await getJson(`/api/recordings/${activeRecordingId}/stop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: els.recordingNameInput.value,
        description: els.recordingDescriptionInput.value,
      }),
    });
    const savedRecordingId = savedRecording.id || activeRecordingId;
    activeRecordingId = "";
    selectedRecordingId = savedRecordingId;
    await refresh();
    if (els.performanceFaultRecording?.querySelector(`option[value="${CSS.escape(savedRecordingId)}"]`)) {
      els.performanceFaultRecording.value = savedRecordingId;
      updatePerformanceFaultReferenceOptions({ adoptClosest: true });
    }
    if (!isCancellingStartup) {
      switchView("cases");
    }
  } catch (error) {
    if (isCancellingStartup) {
      await refresh().catch(() => {});
      if (!activeRecordingId) {
        els.recordingState.textContent = "已取消";
        return;
      }
      els.recordingState.textContent = `取消失败：${error.message}`;
      els.stopRecordingBtn.disabled = false;
      return;
    }
    els.recordingState.textContent = `保存失败：${error.message}`;
    els.stopRecordingBtn.disabled = false;
  }
});

els.suiteSelect.addEventListener("change", () => {
  renderSelectedSuite();
  renderSelectedTarget();
});

els.targetSelect.addEventListener("change", () => {
  renderSelectedSuite();
  renderSelectedTarget();
});

els.buildGraphTargetSelect?.addEventListener("change", () => {
  const target = targets.find((item) => item.id === els.buildGraphTargetSelect.value);
  if (!target || !els.buildGraphDeviceInput) return;
  els.buildGraphDeviceInput.value = deviceIdForPlatform(target.kind === "android" ? "android" : target.kind);
});

els.ciPipelineList?.addEventListener("click", (event) => {
  const card = event.target.closest("[data-ci-pipeline-id]");
  if (!card) return;
  activeCiPipelineId = card.dataset.ciPipelineId;
  els.ciPipelineList.querySelectorAll("[data-ci-pipeline-id]").forEach((item) => {
    item.classList.toggle("active", item.dataset.ciPipelineId === activeCiPipelineId);
  });
  renderCiPipelineDetail(latestCiPipelines.find((item) => item.id === activeCiPipelineId));
});

els.ciPipelineDetail?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-cancel-ci]");
  const retryButton = event.target.closest("[data-retry-ci]");
  if (button) {
    button.disabled = true;
    cancelCiPipeline(button.dataset.cancelCi).catch((error) => {
      button.disabled = false;
      window.alert(`取消失败：${error.message}`);
    });
  } else if (retryButton) {
    retryButton.disabled = true;
    retryCiPipeline(retryButton.dataset.retryCi).catch((error) => {
      retryButton.disabled = false;
      window.alert(`重试失败：${error.message}`);
    });
  }
});

els.ciTriggerForm?.addEventListener("submit", (event) => {
  event.preventDefault();
  const submitButton = els.ciTriggerForm.querySelector('[type="submit"]');
  submitButton.disabled = true;
  createCiPipelineFromForm()
    .catch((error) => {
      els.ciTriggerResult.textContent = `创建失败：${error.message}`;
    })
    .finally(() => {
      submitButton.disabled = false;
    });
});

els.refreshBtn.addEventListener("click", refresh);

async function followPerformanceDiagnosisRun(runId) {
  const terminal = new Set(["passed", "failed", "skipped", "canceled"]);
  for (let attempt = 0; attempt < 600; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1500));
    const run = await getJson(`/api/test-case-runs/${encodeURIComponent(runId)}`);
    if (!terminal.has(run.status)) {
      els.performanceDiagnosisResult.textContent = run.status === "running"
        ? "正在运行场景并采集性能数据…"
        : "诊断任务正在等待执行资源…";
      continue;
    }
    const targetFps = els.performanceDiagnosisTargetFps.value || 60;
    const diagnosis = await getJson(`/api/performance/diagnoses/${encodeURIComponent(runId)}?target_fps=${encodeURIComponent(targetFps)}`);
    if (run.status !== "passed" && diagnosis.status === "insufficient_data") {
      throw new Error(`测试运行${statusText(run.status)}：${run.result_summary || run.log_excerpt || "没有可诊断的数据"}`);
    }
    activePerformanceDiagnosisRunId = runId;
    els.performanceDiagnosisResult.textContent = run.status === "passed"
      ? `诊断完成：${diagnosis.headline}`
      : `测试运行${statusText(run.status)}，但已保留性能诊断：${diagnosis.headline}`;
    await refresh();
    return diagnosis;
  }
  throw new Error("任务仍在后台执行，页面已停止等待；完成后可在诊断历史中查看。 ");
}

els.performanceDiagnosisCase?.addEventListener("change", updatePerformanceDiagnosisPlatforms);
els.performanceDiagnosisPlatform?.addEventListener("change", updatePerformanceDiagnosisDevice);
els.performanceDiagnosisTargetFps?.addEventListener("change", async () => {
  try {
    const diagnoses = await getJson(`/api/performance/diagnoses?limit=12&target_fps=${encodeURIComponent(els.performanceDiagnosisTargetFps.value)}`);
    renderPerformanceDiagnoses(diagnoses);
  } catch (error) {
    els.performanceDiagnosisResult.textContent = `重新分析失败：${error.message}`;
  }
});

els.performanceDiagnosisForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const caseId = els.performanceDiagnosisCase.value;
  if (!caseId) {
    els.performanceDiagnosisResult.textContent = "请先选择一个可运行的测试场景。";
    return;
  }
  const button = els.performanceDiagnosisStart;
  button.disabled = true;
  const previousText = button.textContent;
  button.textContent = "正在创建诊断任务…";
  els.performanceDiagnosisResult.textContent = "正在提交测试场景…";
  try {
    const platform = els.performanceDiagnosisPlatform.value;
    const run = await getJson(`/api/test-cases/${encodeURIComponent(caseId)}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        device_id: els.performanceDiagnosisDevice.value.trim(),
        target_platform: platform,
        package_name: els.packageInput.value,
        performance_tool: els.performanceDiagnosisTool.value,
        install_policy: platform === "android" ? els.caseInstallPolicySelect.value : "never",
        execution_mode: "replay_bridge",
      }),
    });
    activePerformanceDiagnosisRunId = run.id;
    button.textContent = "正在采集…";
    await followPerformanceDiagnosisRun(run.id);
  } catch (error) {
    els.performanceDiagnosisResult.textContent = `诊断失败：${error.message}`;
  } finally {
    button.disabled = false;
    button.textContent = previousText;
  }
});

els.performanceDiagnosisList?.addEventListener("click", async (event) => {
  const item = event.target.closest("[data-diagnosis-run]");
  if (!item) return;
  activePerformanceDiagnosisRunId = item.dataset.diagnosisRun;
  renderPerformanceDiagnoses(latestPerformanceDiagnoses);
});

els.performanceDiagnosisDetail?.addEventListener("click", async (event) => {
  const traceButton = event.target.closest("[data-open-trace]");
  if (traceButton) await openTrace(traceButton.dataset.openTrace, traceButton);
});

function isValidPerformanceControl(run) {
  return run?.status === "completed"
    && run.plan?.control
    && run.evaluation?.experiment_validity === "valid";
}

function performanceReferenceMatchesForm(run, { comparisonOnly = false } = {}) {
  if (!isValidPerformanceControl(run)) return false;
  const sameTarget = run.target_platform === els.performanceFaultPlatform.value
    && run.device_id === els.performanceFaultDevice.value.trim()
    && run.plan?.recording_id === els.performanceFaultRecording.value;
  if (!sameTarget) return false;
  if (comparisonOnly) return true;
  return run.plan?.scenario_id === els.performanceFaultScenario.value.trim()
    && run.plan?.quality_profile === els.performanceFaultQuality.value.trim()
    && run.plan?.build_commit === els.performanceFaultBuild.value.trim()
    && Number(run.plan?.expected_frame_budget_ms) === Number(els.performanceFaultBudget.value);
}

function adoptPerformanceReferenceConfig(run) {
  if (!run?.plan) return;
  els.performanceFaultScenario.value = run.plan.scenario_id || "recorded-latest";
  els.performanceFaultQuality.value = run.plan.quality_profile || "default";
  els.performanceFaultBuild.value = run.plan.build_commit || "local";
  if (Number.isFinite(Number(run.plan.expected_frame_budget_ms))) {
    els.performanceFaultBudget.value = String(run.plan.expected_frame_budget_ms);
  }
}

function updatePerformanceFaultReferenceOptions({ adoptClosest = false } = {}) {
  if (!els.performanceFaultReferenceControl) return;
  const previousId = els.performanceFaultReferenceControl.value;
  const sameTargetControls = latestPerformanceFaultRuns.filter((run) =>
    performanceReferenceMatchesForm(run, { comparisonOnly: true }),
  );
  let compatibleControls = sameTargetControls.filter((run) => performanceReferenceMatchesForm(run));

  if (!compatibleControls.length && adoptClosest && sameTargetControls.length) {
    adoptPerformanceReferenceConfig(sameTargetControls[0]);
    compatibleControls = sameTargetControls.filter((run) => performanceReferenceMatchesForm(run));
  }

  els.performanceFaultReferenceControl.innerHTML = [
    '<option value="">不使用历史对照（首次校准）</option>',
    ...compatibleControls.map((run) => {
      const time = String(run.created_at || "").replace("T", " ").slice(0, 16);
      return `<option value="${escapeHtml(run.id)}">${escapeHtml(time || run.id.slice(0, 8))} · 有效对照</option>`;
    }),
  ].join("");

  const selected = compatibleControls.find((run) => run.id === previousId) || compatibleControls[0];
  if (selected) {
    els.performanceFaultReferenceControl.value = selected.id;
    els.performanceFaultBaselineTitle.textContent = "已自动匹配有效对照";
    els.performanceFaultBaselineDetail.textContent = `${selected.plan.scenario_id} · ${selected.plan.quality_profile} · ${selected.plan.build_commit} · ${Number(selected.plan.expected_frame_budget_ms).toFixed(3)} ms`;
  } else {
    els.performanceFaultReferenceControl.value = "";
    els.performanceFaultBaselineTitle.textContent = "未找到完全匹配的历史对照";
    els.performanceFaultBaselineDetail.textContent = sameTargetControls.length
      ? "现有对照的运行配置不同，系统已避免错误引用；本次将作为首次校准运行。"
      : "当前设备和动作场景尚无有效对照；可直接运行，成功后会成为后续基准。";
  }
}

els.performanceFaultPlatform?.addEventListener("change", () => {
  els.performanceFaultDevice.value = els.performanceFaultPlatform.value === "android"
    ? (selectedDeviceId || "")
    : LOCAL_WINDOWS_CLIENT_ID;
  updatePerformanceFaultReferenceOptions({ adoptClosest: true });
});

els.performanceFaultDevice?.addEventListener("change", () => updatePerformanceFaultReferenceOptions({ adoptClosest: true }));
els.performanceFaultRecording?.addEventListener("change", () => updatePerformanceFaultReferenceOptions({ adoptClosest: true }));
[els.performanceFaultScenario, els.performanceFaultQuality, els.performanceFaultBudget, els.performanceFaultBuild]
  .forEach((input) => input?.addEventListener("change", () => updatePerformanceFaultReferenceOptions()));

function updatePerformanceFaultMode() {
  const disabled = els.performanceFaultControl.value === "true";
  [els.performanceFaultType, els.performanceFaultPattern, els.performanceFaultDuration, els.performanceFaultIntensity, els.performanceFaultAsset]
    .forEach((input) => { input.disabled = disabled; });
  els.performanceFaultWorkload?.querySelectorAll("input, select").forEach((input) => { input.disabled = disabled; });
  const form = els.performanceFaultForm;
  form?.classList.toggle("is-control-mode", disabled);
  const submit = form?.querySelector('[type="submit"]');
  if (submit && !submit.disabled) {
    submit.textContent = disabled
      ? "验证环境并运行对照"
      : "验证环境并开始实验";
  }
}

els.performanceFaultControl?.addEventListener("change", updatePerformanceFaultMode);

function updatePerformanceFaultPatterns() {
  if (!els.performanceFaultPattern || !els.performanceFaultType) return;
  const patterns = {
    game_thread_cpu: [["sustained", "持续"], ["burst", "周期突发"], ["ramp", "渐进增强"]],
    render_thread_cpu: [["sustained", "持续"], ["burst", "周期突发"], ["ramp", "渐进增强"]],
    gpu: [["sustained", "持续分辨率压力"], ["ramp", "渐进分辨率压力"]],
    memory_retention: [["step", "瞬时增长并驻留"], ["growth", "渐进增长"], ["recover", "增长后恢复"]],
    memory_churn: [["sustained", "持续"], ["burst", "周期突发"]],
    memory_bandwidth: [["sustained", "持续读写"], ["burst", "周期突发"], ["ramp", "渐进读写"]],
    synchronous_asset_load: [["sustained", "单次冷加载"]],
  };
  els.performanceFaultPattern.innerHTML = (patterns[els.performanceFaultType.value] || patterns.game_thread_cpu)
    .map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
  const type = els.performanceFaultType.value;
  els.performanceFaultDuration.readOnly = type === "memory_retention";
  if (els.performanceFaultPattern.closest("label")) els.performanceFaultPattern.closest("label").hidden = type === "memory_retention";
  if (type === "memory_retention") els.performanceFaultDuration.value = "5";
  const strengthLabels = {
    game_thread_cpu: "每次 Tick 忙等（ms）", render_thread_cpu: "每次提交忙等（ms）",
    gpu: "内部渲染比例（%）", memory_retention: "目标容量（MiB）",
    memory_bandwidth: "逻辑读写预算（MiB/s）", synchronous_asset_load: "执行次数",
  };
  const strengthLabel = els.performanceFaultIntensity?.closest("label")?.querySelector("span");
  if (strengthLabel) strengthLabel.textContent = `${strengthLabels[type] || "故障强度"}（可留空）`;
  if (els.performanceFaultWorkload) {
    els.performanceFaultWorkload.innerHTML = renderFaultWorkloadFields(type, defaultFaultWorkload(type));
    els.performanceFaultWorkload.hidden = !defaultFaultWorkload(type);
  }
  if (els.performanceFaultIntensity?.closest("label")) {
    els.performanceFaultIntensity.closest("label").hidden = type === "memory_churn";
  }
}

els.performanceFaultType?.addEventListener("change", updatePerformanceFaultPatterns);
updatePerformanceFaultPatterns();
updatePerformanceFaultMode();

els.performanceFaultWorkload?.addEventListener("change", () => {
  if (els.performanceFaultType.value !== "memory_retention") return;
  const workload = readFaultWorkloadFields(els.performanceFaultWorkload, "memory_retention", Number(els.performanceFaultSeed.value));
  els.performanceFaultDuration.value = String(workload.ramp_up_seconds + workload.hold_seconds + workload.ramp_down_seconds);
});

function validatePerformanceFaultForm(control) {
  const requiredText = [
    [els.performanceFaultDevice.value.trim(), "请选择在线设备或填写设备 ID"],
    [els.performanceFaultRecording.value.trim(), "请先录制并选择一个包含动作的测试用例"],
    [els.performanceFaultScenario.value.trim(), "请填写场景标识"],
    [els.performanceFaultQuality.value.trim(), "请填写画质配置"],
    [els.performanceFaultBuild.value.trim(), "请填写构建提交"],
  ];
  const missing = requiredText.find(([value]) => !value);
  if (missing) return missing[1];

  const seed = Number(els.performanceFaultSeed.value);
  const budget = Number(els.performanceFaultBudget.value);
  const baselineTimeout = Number(els.performanceFaultBaselineTimeout.value);
  if (!Number.isSafeInteger(seed) || seed < 0) return "随机种子必须是非负整数";
  if (!Number.isFinite(budget) || budget <= 1 || budget > 1000) return "帧预算必须在 1 到 1000 ms 之间";
  if (!Number.isFinite(baselineTimeout) || baselineTimeout < 5 || baselineTimeout > 120) return "稳定基线超时必须在 5 到 120 秒之间";
  if (control) return "";
  if (els.performanceFaultType.value === "memory_retention") {
    const workload = readFaultWorkloadFields(els.performanceFaultWorkload, "memory_retention", Number(els.performanceFaultSeed.value));
    if ([workload.ramp_up_seconds, workload.hold_seconds, workload.ramp_down_seconds].some((value) => value == null || !Number.isFinite(value) || value < 0)) {
      return "请填写增长、保持和释放三个阶段的时长（允许为 0）";
    }
  }

  const duration = Number(els.performanceFaultDuration.value);
  const intensityText = els.performanceFaultType.value === "memory_churn" ? "" : els.performanceFaultIntensity.value.trim();
  if (!Number.isFinite(duration) || duration < 0.25 || duration > 30) return "故障持续时间必须在 0.25 到 30 秒之间";
  if (intensityText && (!Number.isFinite(Number(intensityText)) || Number(intensityText) <= 0)) return "故障强度必须大于 0，或留空由种子生成";
  if (els.performanceFaultType.value === "synchronous_asset_load" && !els.performanceFaultAsset.value.trim()) {
    return "同步资源加载必须填写尚未驻留的 Unreal 软资源路径";
  }
  return "";
}

async function followPerformanceFaultRun(runId) {
  const terminal = new Set(["completed", "failed", "cancelled"]);
  for (let attempt = 0; attempt < 300; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    const run = await getJson(`/api/performance-faults/runs/${encodeURIComponent(runId)}`);
    if (run.status === "queued") {
      els.performanceFaultCreateResult.textContent = `任务 ${runId} 正在排队，等待目标设备资源…`;
    } else if (run.status === "running") {
      els.performanceFaultCreateResult.textContent = `任务 ${runId} 正在准备客户端、连接 Replay Bridge 并验证稳定基线…`;
    } else if (run.status === "recovering") {
      els.performanceFaultCreateResult.textContent = `任务 ${runId} 正在确认停止并恢复环境…`;
    }
    if (attempt % 2 === 0 || terminal.has(run.status)) await refresh();
    if (!terminal.has(run.status)) continue;
    if (run.status === "failed") {
      throw new Error(run.error || "性能故障任务执行失败");
    }
    if (run.status === "cancelled") {
      throw new Error("性能故障任务已取消");
    }
    const evaluation = run.evaluation || {};
    const validity = evaluation.diagnosis_validity || evaluation.experiment_validity || "inconclusive";
    if (validity !== "valid") {
      const reasons = (evaluation.validity_reasons || []).join("；") || "数据不足";
      throw new Error(`实验结果为 ${validity}：${reasons}`);
    }
    const detectionCount = (run.detection || []).length;
    els.performanceFaultCreateResult.textContent = run.plan?.control
      ? `Control Run 完成：环境有效，误报 ${detectionCount} 个。`
      : `故障实验完成：环境有效，检测 ${detectionCount} 个异常，F1 ${Number(evaluation.f1 || 0).toFixed(3)}。`;
    return run;
  }
  throw new Error("任务仍在后台执行，已停止页面轮询；可在评测记录中继续查看");
}

els.performanceFaultForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = els.performanceFaultForm.querySelector('[type="submit"]');
  const control = els.performanceFaultControl.value === "true";
  const validationError = validatePerformanceFaultForm(control);
  if (validationError) {
    els.performanceFaultCreateResult.textContent = `无法创建：${validationError}`;
    els.performanceFaultCreateResult.classList.add("form-error");
    return;
  }
  els.performanceFaultCreateResult.classList.remove("form-error");
  els.performanceFaultCreateResult.textContent = "正在提交环境验证任务…";
  submit.disabled = true;
  const previousSubmitText = submit.innerHTML;
  submit.textContent = "提交中…";
  const fault = {
    type: els.performanceFaultType.value,
    duration_seconds: Number(els.performanceFaultDuration.value),
    pattern: els.performanceFaultPattern.value,
  };
  const workload = readFaultWorkloadFields(els.performanceFaultWorkload, fault.type, Number(els.performanceFaultSeed.value));
  if (workload) {
    fault.workload = workload;
    fault.workload_version = ["memory_retention", "memory_churn"].includes(fault.type) ? 3 : 2;
    if (fault.type === "memory_retention") fault.duration_seconds = workload.ramp_up_seconds + workload.hold_seconds + workload.ramp_down_seconds;
  }
  if (fault.type !== "memory_churn" && els.performanceFaultIntensity.value) fault.intensity = Number(els.performanceFaultIntensity.value);
  if (els.performanceFaultAsset.value.trim()) fault.asset_path = els.performanceFaultAsset.value.trim();
  try {
    let referenceControlId = els.performanceFaultReferenceControl.value.trim() || null;
    const selectedReference = latestPerformanceFaultRuns.find((run) => run.id === referenceControlId);
    if (referenceControlId && !performanceReferenceMatchesForm(selectedReference)) {
      referenceControlId = null;
      els.performanceFaultReferenceControl.value = "";
      els.performanceFaultBaselineTitle.textContent = "已忽略不兼容的历史对照";
      els.performanceFaultBaselineDetail.textContent = "当前配置与该对照不同，本次将安全地按首次校准运行。";
    }
    const created = await getJson("/api/performance-faults/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_platform: els.performanceFaultPlatform.value,
        device_id: els.performanceFaultDevice.value.trim(),
        plan: {
          seed: Number(els.performanceFaultSeed.value),
          control,
          recording_id: els.performanceFaultRecording.value,
          scenario_id: els.performanceFaultScenario.value.trim(),
          quality_profile: els.performanceFaultQuality.value.trim(),
          expected_frame_budget_ms: Number(els.performanceFaultBudget.value),
          baseline_timeout_seconds: Number(els.performanceFaultBaselineTimeout.value),
          dataset_split: els.performanceFaultDataset.value,
          build_commit: els.performanceFaultBuild.value.trim(),
          reference_control_run_id: referenceControlId,
          faults: control ? [] : [fault],
        },
      }),
    });
    els.performanceFaultCreateResult.textContent = `已创建 ${created.id}，正在等待执行资源…`;
    await refresh();
    await followPerformanceFaultRun(created.id);
  } catch (error) {
    els.performanceFaultCreateResult.classList.add("form-error");
    const referenceMismatch = error.message.includes("reference control run has a different")
      || error.message.includes("reference control run must use the same");
    if (referenceMismatch) {
      els.performanceFaultReferenceControl.value = "";
      updatePerformanceFaultReferenceOptions();
      els.performanceFaultCreateResult.textContent = "无法使用旧对照：运行环境已经变化。系统已清除该对照，请重新提交。";
    } else {
      els.performanceFaultCreateResult.textContent = `执行失败：${error.message}`;
    }
  } finally {
    submit.disabled = false;
    submit.innerHTML = previousSubmitText;
  }
});

els.executionJobList?.addEventListener("click", async (event) => {
  const detailButton = event.target.closest("[data-open-execution-run]");
  if (detailButton) {
    navigateToExecutionRun(detailButton.dataset.openExecutionRun);
    return;
  }
  const button = event.target.closest("[data-cancel-execution-job]");
  if (!button) return;
  button.disabled = true;
  button.textContent = "取消中";
  try {
    await getJson(`/api/execution/jobs/${encodeURIComponent(button.dataset.cancelExecutionJob)}/cancel`, {
      method: "POST",
    });
    await refresh();
  } catch (error) {
    button.disabled = false;
    button.textContent = "取消任务";
    window.alert(`取消失败：${error.message}`);
  }
});

els.executionRunDetail?.addEventListener("click", async (event) => {
  const traceButton = event.target.closest("[data-open-trace]");
  const artifactButton = event.target.closest("[data-open-artifact]");
  const reportButton = event.target.closest("[data-open-run-report]");
  const baselineButton = event.target.closest("[data-promote-baseline]");
  const deleteButton = event.target.closest("[data-delete-run]");
  if (traceButton) {
    await openTrace(traceButton.dataset.openTrace, traceButton);
    return;
  }
  if (artifactButton) {
    await openArtifact(artifactButton.dataset.openArtifact, artifactButton);
    return;
  }
  if (reportButton) {
    await openRunReport(reportButton.dataset.openRunReport);
    return;
  }
  if (baselineButton) {
    try {
      await getJson(`/api/test-case-runs/${encodeURIComponent(baselineButton.dataset.promoteBaseline)}/performance-baseline`, { method: "POST" });
      baselineButton.textContent = "已设为基线";
      baselineButton.disabled = true;
    } catch (error) {
      window.alert(error.message);
    }
    return;
  }
  if (deleteButton) {
    if (!window.confirm("确定删除这条执行记录吗？关联的 Trace、CSV 和报告文件也会一起删除。")) return;
    deleteButton.disabled = true;
    deleteButton.textContent = "删除中";
    try {
      await getJson(`/api/test-case-runs/${encodeURIComponent(deleteButton.dataset.deleteRun)}`, { method: "DELETE" });
      if (activeCaseRunId === deleteButton.dataset.deleteRun) rememberCurrentCaseRun("");
      activeExecutionRunId = "";
      window.history.replaceState(null, "", "#execution");
      await refresh();
    } catch (error) {
      deleteButton.disabled = false;
      deleteButton.textContent = "删除记录";
      window.alert(`删除失败：${error.message}`);
    }
  }
});

function updateChaosGeneratorFields() {
  if (!els.chaosAndroidDevice) return;
  const needsAndroid = ["android", "dual_client"].includes(els.chaosTopology.value);
  els.chaosAndroidDeviceField.hidden = !needsAndroid;
  els.chaosAndroidDevice.disabled = !needsAndroid;
  els.chaosAndroidDevice.required = needsAndroid;
  if (needsAndroid && !els.chaosAndroidDevice.value.trim() && selectedDeviceId) {
    els.chaosAndroidDevice.value = selectedDeviceId;
  }
  const clients = {
    windows: "Windows Client",
    android: "Android Client",
    dual_client: "Windows + Android Client",
  };
  els.chaosTopologyHint.innerHTML = `<div class="chaos-topology-route"><strong>${clients[els.chaosTopology.value]}</strong><span aria-hidden="true">↔</span><strong>Dedicated Server</strong></div><small>${needsAndroid ? "选择已连接的 Android 设备；Windows 端使用平台配置的构建。" : "使用平台配置的 Windows 客户端与专服构建，自动分配本机运行资源。"}</small>`;
  renderChaosFaultChain();
}

function readChaosGeneratorTarget() {
  const topology = els.chaosTopology.value;
  if (!["android", "dual_client"].includes(topology)) return { topology };
  const deviceId = els.chaosAndroidDevice.value.trim();
  if (!deviceId) throw new Error("请选择在线 Android 设备或填写设备 ID");
  return { topology, android_device_id: deviceId };
}

els.chaosTopology?.addEventListener("change", updateChaosGeneratorFields);

function chaosFaultOrderError(chain = chaosFaultChain) {
  if (chain.some((step) => chaosFaultTypes[step.type]?.mustBeFirst) && chaosAnchorActionIndex !== 0) {
    return "同步资源冷加载只能绑定到第 0 个回放动作；请先选择时间轴最开始的位置。";
  }
  const netDriverFaults = chain.filter((step) => ["latency", "jitter", "packet_loss", "disconnect"].includes(step.type));
  if (netDriverFaults.length > 1) return "同一窗口目前只能选择一种 NetDriver 故障；带宽限制可以与它并行。";
  const ueRoles = new Set();
  for (const step of chain.filter((item) => chaosFaultTypes[item.type]?.category !== "network")) {
    if (ueRoles.has(step.target_role_id)) return `角色 ${step.target_role_id} 同一窗口只能运行一个 UE 内部故障。`;
    ueRoles.add(step.target_role_id);
  }
  return "";
}

function warnChaosFaultOrder(message) {
  els.chaosBuilderStatus.textContent = message;
  window.alert(message);
}

els.chaosAddFaultBtn?.addEventListener("click", () => {
  if (chaosFaultChain.length >= 12) {
    els.chaosBuilderStatus.textContent = "一条故障链最多包含 12 个节点。";
    return;
  }
  chaosFaultChain.push(createChaosFault("latency"));
  renderChaosFaultChain();
});

els.chaosFaultChain?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-fault-action]");
  const node = event.target.closest("[data-fault-index]");
  if (!button || !node) return;
  const index = Number(node.dataset.faultIndex);
  const action = button.dataset.faultAction;
  if (action === "remove" && chaosFaultChain.length > 1) chaosFaultChain.splice(index, 1);
  if (["up", "down"].includes(action)) {
    const destination = action === "up" ? index - 1 : index + 1;
    if (destination >= 0 && destination < chaosFaultChain.length) {
      const candidate = [...chaosFaultChain];
      [candidate[destination], candidate[index]] = [candidate[index], candidate[destination]];
      const orderError = chaosFaultOrderError(candidate);
      if (orderError) {
        warnChaosFaultOrder(orderError);
        return;
      }
      chaosFaultChain = candidate;
    }
  }
  renderChaosFaultChain();
});

els.chaosFaultChain?.addEventListener("change", (event) => {
  const workloadField = event.target.dataset.workloadField;
  if (workloadField) {
    const workloadNode = event.target.closest("[data-fault-index]");
    const index = Number(workloadNode.dataset.faultIndex);
    chaosFaultChain[index].workload ||= defaultFaultWorkload(chaosFaultChain[index].type);
    chaosFaultChain[index].workload[workloadField] = event.target.type === "checkbox"
      ? event.target.checked : workloadField === "execution_thread" ? event.target.value
      : event.target.value === "" ? undefined : Number(event.target.value);
    workloadNode.querySelectorAll("[data-workload-field]").forEach((input) => {
      if (input !== event.target && input.dataset.workloadField === workloadField) input.value = event.target.value;
    });
    if (["ramp_up_seconds", "hold_seconds", "ramp_down_seconds"].includes(workloadField)) {
      const workload = chaosFaultChain[index].workload;
      const total = workload.ramp_up_seconds + workload.hold_seconds + workload.ramp_down_seconds;
      if (Number.isFinite(total) && total >= 0.25 && total <= 30 && els.chaosWindowDuration) {
        els.chaosWindowDuration.value = String(total);
        renderChaosFaultChainSummary();
      }
    }
    return;
  }
  const field = event.target.dataset.faultField;
  const node = event.target.closest("[data-fault-index]");
  if (!field || !node) return;
  const index = Number(node.dataset.faultIndex);
  if (field === "group") {
    const groupTypes = chaosFaultGroups.find((group) => group.key === event.target.value)?.types || [];
    const candidates = groupTypes.filter((type) => chaosFaultTypes[type]);
    if (!candidates.length) {
      warnChaosFaultOrder("该分类暂时没有可用故障。");
      renderChaosFaultChain();
      return;
    }
    const previous = chaosFaultChain[index];
    chaosFaultChain[index] = {
      ...createChaosFault(candidates[0]),
      direction: previous.direction,
      target_role_id: previous.target_role_id,
      duration_seconds: previous.duration_seconds,
      recovery_seconds: previous.recovery_seconds,
      max_position_error_2d: previous.max_position_error_2d,
    };
    renderChaosFaultChain();
    return;
  }
  if (field === "type") {
    if (chaosFaultTypes[event.target.value]?.mustBeFirst && chaosAnchorActionIndex !== 0) {
      warnChaosFaultOrder(`${chaosFaultTypes[event.target.value].label} 是冷启动前置条件，只能绑定到第 0 个回放动作。`);
      renderChaosFaultChain();
      return;
    }
    const previous = chaosFaultChain[index];
    chaosFaultChain[index] = {
      ...createChaosFault(event.target.value),
      direction: previous.direction,
      target_role_id: previous.target_role_id,
      duration_seconds: previous.duration_seconds,
      recovery_seconds: previous.recovery_seconds,
      max_position_error_2d: previous.max_position_error_2d,
    };
    renderChaosFaultChain();
    return;
  }
  const stringFields = new Set(["direction", "target_role_id", "pattern", "asset_path"]);
  chaosFaultChain[index][field] = stringFields.has(field) ? event.target.value : Number(event.target.value);
  renderChaosFaultChainSummary();
});

els.chaosRecording?.addEventListener("change", loadChaosSemanticTimeline);
els.chaosBehaviorTimeline?.addEventListener("click", (event) => {
  const category = event.target.closest("[data-chaos-category]");
  if (category) {
    chaosActionCategory = category.dataset.chaosCategory;
    renderChaosBehaviorTimeline();
    return;
  }
  const anchor = event.target.closest("[data-chaos-anchor]");
  if (!anchor) return;
  const candidate = Number(anchor.dataset.chaosAnchor);
  if (chaosFaultChain.some((step) => chaosFaultTypes[step.type]?.mustBeFirst) && candidate !== 0) {
    warnChaosFaultOrder("当前窗口包含同步资源冷加载，它只能放在回放开始前。请先删除该故障再选择其他动作。 ");
    return;
  }
  chaosAnchorActionIndex = candidate;
  renderChaosBehaviorTimeline();
  renderChaosFaultChainSummary();
});
[els.chaosWindowDuration, els.chaosWindowRecovery].forEach((input) => input?.addEventListener("input", renderChaosFaultChainSummary));

els.chaosGeneratorForm?.addEventListener("invalid", (event) => {
  const label = event.target.closest("label")?.querySelector("span")?.textContent || "表单字段";
  els.chaosBuilderStatus.textContent = `${label}填写不正确：${event.target.validationMessage}`;
}, true);

els.chaosGeneratorForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = els.chaosGeneratorForm.querySelector('[type="submit"]');
  submit.disabled = true;
  els.chaosBuilderStatus.textContent = "正在生成并编译测试用例…";
  try {
    const durationSeconds = Number(els.chaosWindowDuration.value);
    const recoverySeconds = Number(els.chaosWindowRecovery.value);
    chaosFaultChain.forEach((step) => {
      step.duration_seconds = durationSeconds;
      step.recovery_seconds = recoverySeconds;
    });
    const orderError = chaosFaultOrderError();
    if (orderError) throw new Error(orderError);
    const invalidStep = chaosFaultChain.find((step) =>
      !Number.isFinite(step.duration_seconds) || step.duration_seconds <= 0
      || !Number.isFinite(step.recovery_seconds) || step.recovery_seconds <= 0
      || !Number.isFinite(step.max_position_error_2d) || step.max_position_error_2d <= 0
      || (chaosFaultTypes[step.type].field && (!Number.isFinite(step[chaosFaultTypes[step.type].field]) || step[chaosFaultTypes[step.type].field] <= 0))
      || (chaosFaultTypes[step.type].requiresAsset && !String(step.asset_path || "").trim())
    );
    if (invalidStep) throw new Error("请检查故障链中的强度、时长、恢复观察和收敛阈值");
    const firstType = chaosFaultChain[0].type;
    const scenario = firstType === "packet_loss" ? "packet_loss_resilience" : firstType === "disconnect" ? "disconnect_recovery" : "latency_resilience";
    const generated = await getJson("/api/chaos/cases/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scenario,
        ...readChaosGeneratorTarget(),
        business_profile: els.chaosBusinessProfile.value,
        seed: Number(els.chaosSeed.value),
        map_name: els.chaosMap.value.trim(),
        recording_id: els.chaosRecording.value || null,
        fault_experiment: {
          anchor_action_index: els.chaosRecording.value ? chaosAnchorActionIndex : 0,
          boundary: "before",
          faults: chaosFaultChain.map((fault) => fault.workload ? {
            ...fault, workload: { ...fault.workload, seed: Number(els.chaosSeed.value) },
          } : fault),
        },
      }),
    });
    els.chaosCaseJson.value = JSON.stringify(generated.case, null, 2);
    els.chaosMap.value = generated.case.map_name;
    renderChaosPlan(generated.plan);
    els.chaosBuilderStatus.textContent = generated.recording
      ? `已生成 1 个并行故障窗口（${chaosFaultChain.length} 个故障），锚定“${generated.recording.name}”动作 #${chaosAnchorActionIndex}。`
      : `已生成 1 个并行故障窗口（${chaosFaultChain.length} 个故障），将在稳态检查后注入。`;
  } catch (error) {
    els.chaosBuilderStatus.textContent = `生成失败：${error.message}`;
  } finally {
    submit.disabled = false;
  }
});

els.chaosPreviewBtn?.addEventListener("click", async () => {
  els.chaosPreviewBtn.disabled = true;
  els.chaosBuilderStatus.textContent = "正在验证用例…";
  try {
    await previewChaosCase();
  } catch (error) {
    els.chaosBuilderStatus.textContent = `验证失败：${error.message}`;
  } finally {
    els.chaosPreviewBtn.disabled = false;
  }
});

els.chaosPreflightBtn?.addEventListener("click", async () => {
  els.chaosPreflightBtn.disabled = true;
  els.chaosBuilderStatus.textContent = "正在检查构建、设备和执行资源…";
  try {
    await previewChaosCase();
    await preflightChaosCase();
  } catch (error) {
    els.chaosBuilderStatus.textContent = error.message;
  } finally {
    els.chaosPreflightBtn.disabled = false;
  }
});

els.chaosRunBtn?.addEventListener("click", async () => {
  els.chaosRunBtn.disabled = true;
  els.chaosBuilderStatus.textContent = "正在验证并创建混沌运行…";
  try {
    await previewChaosCase();
    await preflightChaosCase();
    const run = await getJson("/api/chaos/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ case: readChaosCase(), priority: 50 }),
    });
    els.chaosBuilderStatus.textContent = `已创建 ${run.id}，正在等待拓扑资源。`;
    await refresh();
    await followChaosRun(run.id);
  } catch (error) {
    els.chaosBuilderStatus.textContent = `创建失败：${error.message}`;
  } finally {
    els.chaosRunBtn.disabled = false;
  }
});

els.chaosSaveExperimentBtn?.addEventListener("click", async () => {
  els.chaosSaveExperimentBtn.disabled = true;
  try {
    await previewChaosCase();
    const experiment = await getJson("/api/chaos/experiments", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...chaosExperimentMetadata(), case: readChaosCase() }),
    });
    activeChaosExperimentId = experiment.experiment_id;
    els.chaosBuilderStatus.textContent = `实验已保存：${experiment.name} v${experiment.version}`;
    await refreshChaosExperiments();
  } catch (error) {
    els.chaosBuilderStatus.textContent = `保存失败：${error.message}`;
  } finally {
    els.chaosSaveExperimentBtn.disabled = false;
  }
});

els.chaosSaveExperimentVersionBtn?.addEventListener("click", async () => {
  if (!activeChaosExperimentId) return;
  els.chaosSaveExperimentVersionBtn.disabled = true;
  try {
    await previewChaosCase();
    const experiment = await getJson(`/api/chaos/experiments/${encodeURIComponent(activeChaosExperimentId)}/versions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...chaosExperimentMetadata(), case: readChaosCase() }),
    });
    els.chaosBuilderStatus.textContent = `已保存不可变版本：${experiment.name} v${experiment.version}`;
    await refreshChaosExperiments();
  } catch (error) {
    els.chaosBuilderStatus.textContent = `保存版本失败：${error.message}`;
  } finally {
    els.chaosSaveExperimentVersionBtn.disabled = !activeChaosExperimentId;
  }
});

els.chaosRunCampaignBtn?.addEventListener("click", async () => {
  const raw = window.prompt("每个变体重复次数（将同时创建同场景无故障基线）", "3");
  if (raw === null) return;
  const repetitions = Number(raw);
  if (!Number.isInteger(repetitions) || repetitions < 1 || repetitions > 20) {
    els.chaosBuilderStatus.textContent = "重复次数必须是 1 到 20 的整数";
    return;
  }
  els.chaosRunCampaignBtn.disabled = true;
  try {
    await previewChaosCase();
    const campaign = await getJson("/api/chaos/campaigns", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ variants: [{ name: "current", case: readChaosCase() }], repetitions, include_control: true, priority: 50 }),
    });
    els.chaosBuilderStatus.textContent = `已创建回归批次 ${campaign.campaign_id}，共 ${campaign.run_count} 条运行`;
    await refresh();
  } catch (error) {
    els.chaosBuilderStatus.textContent = `创建回归批次失败：${error.message}`;
  } finally {
    els.chaosRunCampaignBtn.disabled = false;
  }
});

els.chaosRunStatusFilter?.addEventListener("change", () => refresh().catch((error) => {
  els.chaosBuilderStatus.textContent = `筛选运行失败：${error.message}`;
}));

els.chaosCompareRunsBtn?.addEventListener("click", async () => {
  const runIds = [...document.querySelectorAll("[data-compare-chaos-run]:checked")].map((item) => item.dataset.compareChaosRun);
  try {
    const comparison = await getJson("/api/chaos/runs/compare", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ run_ids: runIds }),
    });
    els.chaosRunComparison.innerHTML = `<div class="chaos-run-stats">${comparison.runs.map((run) => `<span><b>${escapeHtml(run.experiment_name || run.variant_name || run.id)}</b> · ${escapeHtml(run.status)} · 业务 ${escapeHtml(run.business_outcome || "未判定")} · 断言 ${Number(run.assertion_pass_count)}/${Number(run.assertion_count)}</span>`).join("")}</div>`;
  } catch (error) {
    els.chaosRunComparison.innerHTML = `<p class="agent-validation-errors">对比失败：${escapeHtml(error.message)}</p>`;
  }
});

els.chaosExperimentList?.addEventListener("click", async (event) => {
  const loadButton = event.target.closest("[data-load-chaos-experiment]");
  const versionsButton = event.target.closest("[data-versions-chaos-experiment]");
  const copyButton = event.target.closest("[data-copy-chaos-experiment]");
  const runButton = event.target.closest("[data-run-chaos-experiment]");
  const button = loadButton || versionsButton || copyButton || runButton;
  if (!button) return;
  button.disabled = true;
  try {
    const experimentId = loadButton?.dataset.loadChaosExperiment
      || versionsButton?.dataset.versionsChaosExperiment
      || copyButton?.dataset.copyChaosExperiment
      || runButton?.dataset.runChaosExperiment;
    if (loadButton) {
      const experiment = await getJson(`/api/chaos/experiments/${encodeURIComponent(experimentId)}`);
      activeChaosExperimentId = experiment.experiment_id;
      els.chaosExperimentName.value = experiment.name;
      els.chaosExperimentOwner.value = experiment.owner || "";
      els.chaosExperimentTags.value = (experiment.tags || []).join(", ");
      els.chaosCaseJson.value = JSON.stringify(experiment.case, null, 2);
      await previewChaosCase();
      renderChaosExperiments(latestChaosExperiments);
      els.chaosBuilderStatus.textContent = `已载入 ${experiment.name} v${experiment.version}；修改后可保存为新版本。`;
    } else if (versionsButton) {
      const versions = await getJson(`/api/chaos/experiments/${encodeURIComponent(experimentId)}/versions`);
      const selected = window.prompt(`可用版本：${versions.map((item) => `v${item.version} (${String(item.plan_digest || "").slice(0, 8)})`).join("、")}。输入要载入的版本号：`, String(versions[0]?.version || 1));
      if (selected === null) return;
      const version = Number(selected);
      if (!Number.isInteger(version) || version < 1) throw new Error("版本号无效");
      const experiment = await getJson(`/api/chaos/experiments/${encodeURIComponent(experimentId)}?version=${version}`);
      activeChaosExperimentId = experiment.experiment_id;
      els.chaosCaseJson.value = JSON.stringify(experiment.case, null, 2);
      await previewChaosCase();
      els.chaosBuilderStatus.textContent = `已载入历史版本 ${experiment.name} v${experiment.version}`;
    } else if (copyButton) {
      const source = latestChaosExperiments.find((item) => item.experiment_id === experimentId);
      const name = window.prompt("副本名称", `${source?.name || "混沌实验"} - 副本`);
      if (name === null) return;
      if (!name.trim()) throw new Error("副本名称不能为空");
      const copied = await getJson(`/api/chaos/experiments/${encodeURIComponent(experimentId)}/copy`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim() }),
      });
      activeChaosExperimentId = copied.experiment_id;
      els.chaosExperimentName.value = copied.name;
      els.chaosExperimentOwner.value = copied.owner || "";
      els.chaosExperimentTags.value = (copied.tags || []).join(", ");
      els.chaosCaseJson.value = JSON.stringify(copied.case, null, 2);
      await refreshChaosExperiments();
      els.chaosBuilderStatus.textContent = `已复制为 ${copied.name}`;
    } else {
      const run = await getJson(`/api/chaos/experiments/${encodeURIComponent(experimentId)}/runs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ priority: 50 }),
      });
      els.chaosBuilderStatus.textContent = `已从实验库创建 ${run.id}，正在等待拓扑资源。`;
      await refresh();
      await followChaosRun(run.id);
    }
  } catch (error) {
    els.chaosBuilderStatus.textContent = `实验库操作失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

els.chaosRunList?.addEventListener("click", async (event) => {
  const evidenceButton = event.target.closest("[data-chaos-observations]");
  const acknowledgementButton = event.target.closest("[data-ack-chaos-cleanup]");
  if (evidenceButton || acknowledgementButton) {
    const target = evidenceButton || acknowledgementButton;
    target.disabled = true;
    try {
      if (evidenceButton) {
        const id = evidenceButton.dataset.chaosObservations;
        const offset = chaosObservationPages.get(id)?.next_offset || 0;
        const page = await getJson(`/api/chaos/runs/${encodeURIComponent(id)}/observations?offset=${offset}`);
        chaosObservationPages.set(id, page);
        renderChaosRuns(latestChaosRuns);
      } else {
        const note = window.prompt("确认故障已撤销、游戏及失联 Worker 已停止。请输入核实方式和处理记录（至少 5 个字符）；确认后将解除资源隔离。业务结果不会改为通过。");
        if (note === null) return;
        if (note.trim().length < 5) throw new Error("请填写至少 5 个字符的核实记录");
        await getJson(`/api/chaos/runs/${encodeURIComponent(acknowledgementButton.dataset.ackChaosCleanup)}/acknowledge-cleanup`, {
          method: "POST", body: JSON.stringify({ environment_verified: true, note: note.trim() }),
        });
        await refresh();
      }
    } catch (error) {
      window.alert(error.message);
    } finally {
      target.disabled = false;
    }
    return;
  }
  const button = event.target.closest("[data-cancel-chaos-run]");
  if (!button) return;
  button.disabled = true;
  try {
    await getJson(`/api/chaos/runs/${encodeURIComponent(button.dataset.cancelChaosRun)}/cancel`, {
      method: "POST",
    });
    await refresh();
  } catch (error) {
    button.disabled = false;
    window.alert(`取消失败：${error.message}`);
  }
});

updateChaosGeneratorFields();
renderChaosFaultChain();

window.setInterval(async () => {
  const chaosViewVisible = document.querySelector('.view[data-view="chaos"].active');
  const hasActiveRun = latestChaosRuns.some((run) => ["queued", "running"].includes(run.status));
  if (!chaosViewVisible && !hasActiveRun) return;
  try {
    renderChaosRuns(await getJson("/api/chaos/runs"));
  } catch (_error) {
    // The main health banner owns connection errors; keep background polling quiet.
  }
}, 2000);

const initialLocation = parseViewHash();
initializeAgentConnection();
if (initialLocation.viewName === "execution") activeExecutionRunId = initialLocation.params.get("run") || "";
if (viewMeta[initialLocation.viewName] || ["agent", "test-design"].includes(initialLocation.viewName)) switchView(initialLocation.viewName);

refresh().catch(async (error) => {
  try {
    await getJson("/api/health");
    els.runList.innerHTML = `<p class="step">后端已连接，但页面数据加载失败：${escapeHtml(error.message)}</p>`;
  } catch (healthError) {
    els.runList.innerHTML = `<p class="step">无法连接后端服务：${escapeHtml(healthError.message)}</p>`;
  }
});

