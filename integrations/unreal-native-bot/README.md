# Lyra 原生行为树 BotClient

复用 `/ShooterCore/Bot/BT/BT_Lyra_Shooter_Bot` 的原生分支、装饰条件、黑板和 EQS 查询，为每个网络客户端生成独立的运行时副本。客户端不创建或接管 AIController；替换 MoveTo、Shoot、Reload、Focus 等依赖 AIController 的执行节点，使用 PlayerController 输入与客户端导航。

安装到已有 LyraTestAgent 插件：

```powershell
python integrations/unreal-native-bot/install.py E:\unreal\Project\LyraStarterGame
```

安装器保留原文件到项目 `Saved/NativeBotMigration`，增加 NavigationSystem 依赖、客户端 AI/导航配置及原生 Bot 资源的 Cook 路径。然后使用同一 UE 版本重新编译、Cook 和打包 LyraClient、LyraServer。平台仍选择 `autonomous_combat`；未上报原生树标记的旧客户端会被拒绝。

引擎内资源验证：`UnrealEditor-Cmd.exe <project> -run=LyraNativeBotValidation -unattended -nullrhi -Report=<report.json>`。

感知使用 Lyra 原生 `UAIPerceptionComponent`，从 `B_AI_Controller_LyraShooter` 复制各项 Sense 配置，保留原生 `PerceivedActors` 生成器、视野角度、距离、遮挡和记忆规则。仅适配感知接口入口和已复制角色的队伍信息；本地感知代理不接管角色。死亡时注销并清除感知，复活后绑定新 Pawn。客户端血量复制没有攻击者，只有取得真实攻击者的伤害事件才送入原生 Damage Sense。

服务端 `NumBots` 不计入联网客户端人数。客户端只能感知已复制、已加载的对象。战斗距离作为 EQS 评分参考；固定场景种子不保证逐帧确定性回放。
