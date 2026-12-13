# Lyra TestOps

面向 Unreal Engine Lyra 的跨平台游戏自动化测试平台，支持 Android 真机和 Windows 客户端、专用服务器。

提供设备管理、用例编排、操作录制与回放、性能分析和故障注入，并支持 AI 辅助生成测试用例。

## 本地运行

准备 Windows、Python 3.12、Docker、MySQL 和 RabbitMQ。参考 [.env.example](.env.example) 配置本地环境，实机测试还需 Unreal 工程和 Android SDK。

```powershell
python -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
.\start_backend.ps1 -WorkerMode embedded -SkipMcp
```

启动后访问 [测试控制台](http://127.0.0.1:18080/ui/)。
