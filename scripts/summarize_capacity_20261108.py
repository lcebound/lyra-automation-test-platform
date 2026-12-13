"""Build the session report from saved successful and failed benchmark evidence."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/"data/platform_pressure"


def main():
    runs=[]
    excluded={"20261108-smoke","20261108-node-smoke","20261108-node-matrix",
        "20261108-task-api","20261108-telemetry"}
    for directory in sorted(BASE.glob("20261108-*")):
        path=directory/"results.json"
        if directory.name in excluded or not path.is_file():
            continue
        for report in json.loads(path.read_text(encoding="utf-8"))["stages"]:
            kind=("windows_node" if "target_workers" in report else "task_api" if "concurrent_http_clients" in report
                  else "telemetry" if report["workload"]["report_interval"]==.25 else "platform")
            record=dict(run=directory.name,kind=kind,result=report,
                evidence=str(path.relative_to(ROOT)).replace("\\","/"))
            if kind=="windows_node":
                sample_path=directory/f"workers-{report['target_workers']}"/"samples.json"
                if sample_path.exists():
                    samples=json.loads(sample_path.read_text())
                    record["initial_free_mib"]=samples[0]["free_mib"] if samples else None
                if not report["passed"]:
                    worker_logs=directory/f"workers-{report['target_workers']}"/"artifacts"/"workers"
                    record["diagnostic_error_counts"]={
                        "mysql_connection_limit_log_files":sum("Too many connections" in item.read_text(encoding="utf-8",errors="replace")
                            for item in worker_logs.rglob("*.log")),
                        "sqlite_busy_receipts":sum("database is locked" in error for error in report.get("errors",[]))}
            runs.append(record)
    def confirmed(kind,duration):
        cases=[r for r in runs if r["kind"]==kind and r["result"]["passed"]
               and r["result"].get("duration_seconds",r["result"].get("seconds",0))>=duration]
        if kind=="windows_node":
            cases=[r for r in cases if r["run"].startswith("20261108-fixed-node-")]
        elif kind=="platform":
            cases=[r for r in cases if r["result"].get("lease_services_before_stop") and r["result"].get("observation_index_enabled")]
        elif kind=="telemetry":
            cases=[r for r in cases if r["result"].get("observation_index_enabled")]
        if not cases:
            raise RuntimeError(f"No {duration}s confirmed case for {kind}")
        return max(cases,key=lambda r:r["result"].get("target_workers",r["result"].get("simulated_device_clients",0)))
    node=confirmed("windows_node",120)
    platform=confirmed("platform",180)
    telemetry=confirmed("telemetry",90)
    api=max((r for r in runs if r["kind"]=="task_api" and r["result"]["passed"]),
            key=lambda r:r["result"]["successful_requests_per_second"])
    api_cases=[r["result"] for r in runs if r["kind"]=="task_api"]
    environment=json.loads((BASE/"20261108-environment.json").read_text())
    files=["scripts/benchmark_platform_pressure.py","scripts/benchmark_node_business.py",
        "scripts/benchmark_task_api.py","scripts/benchmark_central_capacity.py",
        "scripts/benchmark_capacity_matrix.py","scripts/benchmark_mq_comparison.py",
        "scripts/verify_capacity_boundaries.py","scripts/summarize_capacity_20261108.py",
        "scripts/verify_node_headroom.py","backend/tests/test_node_leases.py",
        "backend/tests/test_pressure_process_accounting.py","backend/app/device_worker.py",
        "backend/app/services/worker_services.py","backend/app/services/node_runtime.py",
        "backend/app/services/node_leases.py","backend/app/services/device_access.py",
        "backend/app/services/execution_queue.py","backend/app/services/central_scheduler.py",
        "backend/app/services/performance_delivery.py","backend/app/services/performance_publisher.py",
        "backend/app/services/performance_mq.py","backend/app/services/performance_ingest.py",
        "backend/app/main.py","backend/app/storage/schema.py","backend/app/storage/migrations.py"]
    summary=dict(date="2026-11-08",timezone="Asia/Hong_Kong",environment=environment,
        maximum_verified=dict(windows_node_120s=node,platform_180s=platform,telemetry_90s=telemetry,
            task_api_peak_tested_30s_mean=api),runs=runs,
        source_sha256={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in files})
    (BASE/"20261108-final-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    n,p,t,a=(case["result"] for case in (node,platform,telemetry,api))
    api_concurrency=max(r["concurrent_http_clients"] for r in api_cases if r["passed"])
    api_failed=min(r["concurrent_http_clients"] for r in api_cases if not r["passed"])
    failed_nodes=[r["result"] for r in runs if r["kind"]=="windows_node"
        and r["run"].startswith("20261108-fixed-node-") and not r["result"]["passed"]
        and r["result"]["target_workers"]>n["target_workers"]]
    closest_node_failure=min(failed_nodes,key=lambda r:r["target_workers"]) if failed_nodes else None
    lines=["# 2026-11-08 平台与 Windows 执行节点容量实测", "",
        "本报告针对当前代码、这台 Windows 和下述负载。设备端使用合成数据；没有 Android OS、APK、游戏、截图、录屏、USB 或实际设备 ADB 工作负载。所有容量都是满足指定指标的最大已验证档位，不是理论最大值或长期运行认证。", "",
        "## 结论", "", "| 测量对象 | 本轮已验证值 | 时长及主要指标 |", "|---|---|---|",
        f"| 单台 Windows 执行框架 | **{n['target_workers']} 个独立设备 Worker 同时执行** | {n['duration_seconds']} 秒；每个 Worker 每秒 1 批×20 个采样；接管 P95 {n['p95_ready_to_start_seconds']:.2f} 秒，数据可见 P95 {1000*n['performance_visible_p95_seconds']:.0f} ms |",
        f"| 平台完整业务链路 | **{p['simulated_device_clients']} 路模拟客户端** | {p['duration_seconds']:.0f} 秒；实测 {p['performance_report_rps']:.2f} 批/秒，HTTP P95 {1000*p['http_p95_seconds']:.0f} ms，数据可见 P95 {1000*p['performance_persist_visibility_p95_seconds']:.0f} ms |",
        f"| 性能数据采集→入库链路 | **{t['performance_report_rps']:.2f} 批/秒，约 {20*t['performance_report_rps']:.0f} 个采样/秒** | {t['duration_seconds']:.0f} 秒；{t['simulated_device_clients']} 路×每秒4批×每批20个采样；数据可见 P95 {1000*t['performance_persist_visibility_p95_seconds']:.0f} ms |",
        f"| 单 API 基础任务创建与持久化 | **最高已测30秒平均 {a['successful_requests_per_second']:.2f} 次/秒** | 四个发压进程；HTTP P95 {1000*a['p95_response_seconds']:.0f} ms；最高通过 HTTP 并发档 {api_concurrency}，{api_failed} 并发未通过 |", "",
        "Windows 数字表示真实并行 Worker 数，不是空等任务计数，也不是真机控制上限。平台数字表示持续参与任务轮转与上报的模拟客户端数，不等于每个时刻都有这么多个任务运行，也不等于 HTTP 在途请求数。任务创建数字只涵盖接单和持久化，没有执行和性能上报。", "",
        f"单机最终复验调度开始时可用物理内存约{node.get('initial_free_mib',0)/1024:.2f}GiB，运行中最低{n['minimum_free_mib']/1024:.2f}GiB；硬件总内存约32GB。后台内存占用会改变单机可承载数量。", "",
        "## 如何测量", "",
        "硬件为 Ryzen 7 7745HX、8核16线程、约32GB内存。服务端、发压端都在同一物理 Windows 上，保留原有浏览器和开发服务；不是独占机器认证。MySQL 8.0.36 使用独立随机端口和临时数据目录，buffer pool 256MiB、max_connections 200、提交刷盘；RabbitMQ 4.1 使用已有镜像创建隔离容器，限制2CPU/1GiB。单API、单Scheduler、单独性能消费者。", "",
        "1. 单机使用真实 NodeRuntime、真实 Windows Job Object 和每设备独立的 Worker 进程。保留生产工厂、CAS接管、节点集中续租、授权校验、持久缓冲、MQ发布确认、消费者入库、回执、清理与终态提交；只将 Android 执行体替换成持续校验和每秒20个模拟采样。每路必须有持续数据。目标全部进入 running 后开始共同稳态窗口。", "",
        "2. 平台测试使用四个独立发压进程、四个逻辑节点身份和节点MQ队列；每路通过真实HTTP创建任务，经Scheduler/MQ接管，每5秒续租、每秒上报20个采样，约10秒完成、清理并创建下一任务。使用生产服务路径，但这组不为每个模拟设备启动独立OS进程，因此不会把发压端进程内存混同为设备Worker内存。四个逻辑节点不代表四台物理Windows。", "",
        "3. 性能链路测试将上报频率提高到每秒4批、每批20个采样，将任务周期延长到120秒，减少频繁派工干扰。若稳态内没有HTTP请求，HTTP延迟和成功率标记为不适用，不能把零请求错误解释为0%成功；预热创建任务仍检查错误和持久化审计。", "",
        "4. 任务创建测试使用四个独立发压进程，仅调用真实创建任务接口，不启动Scheduler和Worker；逐档增加同时在途HTTP请求数，并核对成功响应、数据库任务数和审计数。每档使用新数据库，成功吞吐的时间分母包含最后在途请求的排空。单个发压进程先占满一核的初测已排除。", "",
        "5. 先逐档加压，再缩小通过/失败档之间的范围，并对最高通过档延长复验。单机要求接管P95≤30秒；业务请求和采样生成到数据库首次可见P95≤1秒；HTTP成功率≥99.9%；持续上报和平均活跃任务至少达到目标90%；单机还要求每路达到目标上报量90%。保留至少2GiB可用物理内存，触线主动停测。", "",
        "6. 测量探针约每250ms读取最近5秒的已提交批次标识，最终全量核对每条消息标识、结束记录、任务终态、资源占用和本地缓冲。延迟包含探针观察间隔，是保守可见延迟；P95不表示所有消息都满足这个数值。不能以本地缓冲清空代替MySQL提交完成。", "",
        "## 逐档证据", "", "| 类别 | 负载档 | 目标稳态窗口(s) | 主要吞吐/秒 | P95(ms) | 通过 | 记录 |", "|---|---:|---:|---:|---:|---|---|"]
    for case in runs:
        r=case["result"];kind=case["kind"]
        target=r.get("target_workers",r.get("simulated_device_clients",r.get("concurrent_http_clients")))
        duration=r.get("duration_seconds",r.get("seconds"))
        rate=r.get("steady_report_rps",r.get("performance_report_rps",r.get("successful_requests_per_second")))
        latency=r.get("performance_visible_p95_seconds",r.get("performance_persist_visibility_p95_seconds",r.get("p95_response_seconds")))
        lag=f"{1000*latency:.0f}" if latency is not None else "—"
        previous=((kind=="windows_node" and not case["run"].startswith("20261108-fixed-node-"))
            or (kind in {"platform","telemetry"} and not r.get("observation_index_enabled")))
        label=kind+(" †" if previous else "")
        lines.append(f"| {label} | {target} | {duration:.0f} | {rate:.2f} | {lag} | {'是' if r['passed'] else '否'} | [{case['run']}](../{case['evidence']}) |")
    lines += ["", "windows_node和telemetry的吞吐单位是性能批次/秒；platform同样列采样批次/秒，且包含任务轮转；task_api列成功创建任务/秒。不同负载不能混在一起排序。†表示续租或观察探针修正前的基线/故障证据，不用于最终新版本容量选择。", "",
        "## 结论边界与瓶颈", "",
        f"- 最终单机120秒通过档为{n['target_workers']}；最近的更高失败档为{closest_node_failure['target_workers'] if closest_node_failure else '尚未取得'}，停止原因{closest_node_failure['stop_reason'] if closest_node_failure else '无记录'}。复验时后台可用内存比最初增加，因此继续扩大Worker数，而没有把早期96路的内存保护当成固定上限。相邻档位分辨率为8个Worker。", "",
        "- 单机96路初测触及2GiB物理内存保留线而主动停止，未完成目标稳态窗口；这是本次背景负载下的资源保护边界，不是程序写死只能管理96台，也不表示最大值精确到一台。单机测试仅覆盖基础Worker框架和合成采样，复杂自动化、故障注入、截图、录屏、Trace及真机ADB的成本尚未纳入。", "",
        "- 扩容后的高档位还实际碰到MySQL测试配置的200连接限制：200/208路目标曾停留在约195个已接管任务，Worker日志出现Too many connections；224路同时出现本地SQLite缓冲写锁错误。失败档的相关日志文件数和错误回执数记录在汇总JSON，未将这些失败档的进程峰值当成可用容量。", "",
        "- 平台240路90秒初测的HTTP全部成功、数据最终全部入库，但平均活跃任务和持续上报速率低于目标90%，因此明确判为未通过。不能把峰值running数量或最终排空的任务总数当成持续容量。", "",
        "- 224与240路初测中，MySQL COMMIT平均等待分别约10.05ms、12.89ms，候选任务查询平均约5.94ms、9.92ms。SQL累计等待包含并行重叠，不能直接当墙钟时间相加。结合吞吐平台，事务提交和候选查询值得继续分析；这只是瓶颈线索，并非RabbitMQ产品吞吐极限的证明。", "",
        "- 网关连接、Android真机/USB带宽、游戏渲染、录屏、Agent/LLM并发、多物理Windows部署和高可用切换未测试。当前180秒最长完整业务复验只能证明短时间持续负载，不是小时级长期稳定性结论。", "",
        "- 性能缓冲和MQ容量是配置限制：每节点本地待发数据默认256MiB，性能MQ队列默认512MiB且满后拒绝发布，单条消息上限512KiB。这些不是本轮测出的吞吐上限；积压可承受时长取决于实际消息大小和生产/消费差。", "",
        "## 测量修正与复现", "",
        "全局可见性探针还暴露了观察开销：生产分页索引以session_id开头，跨会话只按received_at过滤不能直接使用它，192路旧180秒记录中663次探针累计检查约1100万行。隔离测试库因此增加专用覆盖索引(received_at,stream_id,sequence,is_final)，并保存EXPLAIN；正式库与生产迁移没有增加该索引。额外索引的写入成本仍计入压力，它用于避免测试工具扫描全历史拖慢被测系统。最终平台和采样链路容量使用修正后重测数据。", "",
        "长测还发现并复现了生产续租服务的Windows UDP问题：节点给已经关闭端口的客户端回包后，下一次接收可能抛出ConnectionResetError，原处理会让整个共享续租线程退出。现已将这种单客户端ICMP错误作为无效报文处理，保留服务运行；补充真实本机UDP关闭端口回归，相关15项检查通过。旧232/224路长测出现同类续租级联失败，保留为故障证据，不能据此直接推断硬件或MQ容量。最终结论重新选择修复后的压力结果，并核对续租服务在停测前仍健康。正式服务未因代码修改而自动重启或升级。", "",
        "早期单机适配器重复注册处理器、收尾过早未等消费端提交、单进程发压先饱和、纯采样窗口零HTTP请求误判的调试轮次均保留原日志并排除容量结论。Windows PID复用还可能使旧父PID关系误计其他程序的进程树内存；已增加进程创建时间校验和专项测试，最终复验使用修正后的统计。初轮真实并发数、系统可用物理内存及持久化核对来自独立来源，不依赖这项进程树计数。", "",
        "入口为 scripts/benchmark_node_business.py、scripts/benchmark_platform_pressure.py、scripts/benchmark_task_api.py；复验驱动为 scripts/verify_capacity_boundaries.py。参数、逐请求/逐批事件、采样、日志、MySQL汇总保存在各轮目录。最终汇总含源码SHA-256：[20261108-final-summary.json](../data/platform_pressure/20261108-final-summary.json)。", "",
        "测试只使用新建隔离库、随机端口和随机命名测试容器。收尾检查确认测试专用进程和RabbitMQ容器已退出；原有两个原生MySQL进程与既有开发容器保留，没有重启正式服务、迁移正式库或清理正式数据。检查记录位于最终汇总的environment.cleanup。"]
    (ROOT/"backend/CAPACITY_RESULTS_20261108.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(json.dumps(dict(node=n["target_workers"],platform=p["simulated_device_clients"],
        telemetry_batches_per_second=t["performance_report_rps"],task_creation_rps=a["successful_requests_per_second"])))


if __name__=="__main__":
    main()
