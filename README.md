# Unreal 游戏自动化测试平台

面向 Unreal Lyra 的测试平台，支持 Android 真机和 Windows Client / Dedicated Server。

- 管理设备、测试用例和持久化执行队列。
- 通过 ADB、Gauntlet、CQTest 执行测试，支持录制回放、性能采集和故障注入。
- 使用 AI 辅助生成测试用例和 C++ 测试草稿，支持人工审查。

## 运行

需要 Windows、Python 3.12、Node.js 和 Docker（MySQL）；真实游戏测试还需配置 Unreal Engine 与 Android SDK。

```powershell
python -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -r backend/requirements-dev.txt
.\start_backend.ps1
```

启动后打开 [控制台](http://127.0.0.1:18080/ui/)。参考 `.env.example` 配置项目路径、访问令牌和模型 Key，真实执行需关闭 demo 模式。外置 Worker 使用 `.\start_worker.ps1`，并与 API 配置相同的 `LYRA_WORKER_TOKEN`。

## 测试

```powershell
$env:PYTHONPATH=(Resolve-Path backend).Path
backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests
node --test frontend/tests/*.test.cjs
```

`backend/` 为 FastAPI 后端，`frontend/` 为控制台，`LyraTestAgent/` 为用例生成 Agent，`game-test-agent/` 为调查服务。

生成索引与运行产物保留在本地；首次使用生成 Agent 时运行 `backend/.venv/Scripts/python.exe LyraTestAgent/run_mvp.py "生成武器测试" --build-indexes`。密钥只放在环境变量或被 Git 忽略的本地配置中。
