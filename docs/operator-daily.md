# 算子性能 Daily

[Daily operator evaluations](https://github.com/vincentzhu007/msl-kanban/actions/workflows/daily-operators.yml) 在北京时间 04:00 触发。与 03:00 的模型评测共用 dog Runner。排队和设备等待会推迟实际测量。两个开关 `DAILY_ENABLED` 和 `OPERATOR_DAILY_ENABLED` 均为 `true` 时才自动运行。只关闭后者即可暂停算子评测。

## 手动补测

在 Actions 的 **Daily operator evaluations → Run workflow** 选择 main。日期留空表示北京时间当天，也可指定 `YYYYMMDD`。可以选单个算子或 `all`。同一日期、提交和包 SHA-256 的完整记录会跳过。勾选 `force` 会保留原记录并另存一次复测。无官方包时显示 `NO_BUILD`，待构建发布后按原日期补测。

看板横轴采用包发布日期。实测时间另存为 `measured_start` 和 `measured_date`。在[算子性能](https://msl-kanban.pages.dev/operators)选择版本和规格即可查看 SDK 耗时、RunSync、带宽、Perfetto 及原始 VCD。

## 测量范围与发布

- 首期为 Kirin 9030 上的 13 个算子、47 个模型规格。取首批 Daily 的规格说明与 pytest 节点，再与 `models.json` 核对。历史耗时和波形不参与新测量。只跑模型关联用例，不自动扩展至其他平台。
- 复用模型 Daily 的发现和下载逻辑。校验官方 Linux x64 压缩包及内含的算子安装包。每轮在新容器安装并逐文件核对，重新生成 OMC。测试驱动只负责生成输入、运行和校验，不编译替代算子。
- 只使用指定的 9030 USB 设备。连续空闲 60 秒才运行，最多等待 90 分钟。其他任务已占用 BinRunner 转发或正在推理时等待，不重启应用、不替换已有转发。运行期间若失去独占则停止该轮发布。
- 每个规格用 BinRunner EXTREME 预热 3 次、实测 10 次。目标 NPU 节点的 SDK 耗时和整图 RunSync 墙钟均为微秒。pytest 返回成功、JUnit 通过且采样完整才接收。
- 对同一 OMC 提取 ELF、tiling、block 数和工作区并回放同一批输入。在 CANN 9.2 的私有模拟器副本中只打开 `STAT.aicore_trace_enable`。短任务归档完整波形，长任务保留前 32,000 个模拟周期。BUSY、pop、retire 来自 VCD，独立的指令轨道来自同一次回放的日志。仿真时间不参与实机统计。
- 同一算子缺少任何规格时，该组不发布。其他完整组可发布，任务会报告失败和缺项。仅在最新 main 的临时工作树写入索引、运行 JSON 和按内容哈希归档的流水文件。推送遇到竞争时重新合并，禁止强推。发布后沿用现有静态网站部署流程。

## 采集机部署

GitHub Runner 只负责调度与发布。宿主机采集服务监听 `127.0.0.1:28739`，通过 TLS 接收固定参数，并用 [GitHub Actions OIDC](https://docs.github.com/en/actions/reference/security/oidc) 校验请求身份，不提供执行任意命令或上传脚本的入口。Runner 沿用 host 网络，无需 Docker socket。更新采集脚本后，在无活动任务时单独部署审核过的副本。服务不自动执行远端提交的代码。

1. 在采集账户的私有目录建立 `worker/`、`results/`。将此仓库的 `scripts/` 和 `kanban/operator-data/` 放入 worker。后者只需要 models.json 和初始 20261206 的 9030 规格记录。使用 Python 3.10 以上、PyJWT（含 cryptography）、curl、hdc、已签名的 BinRunner 1.5.x 和已核验的 kirin-ddk。镜像摘要见 common.py。
2. 在 mslite_internal 的模型 UT 版本导出以下测试驱动。校验摘要必须与 common.py 一致。驱动包仅保存在采集机。

```bash
git archive --format=tar.gz -o driver.tar.gz a50e803363ad2544426257b0588d89bc5667235b \
  tests mslite_internal/torch_plugins pyproject.toml
sha256sum driver.tar.gz
```

3. 在私有目录保存 `local.json`，字段 `driver` 为上述包的绝对路径，`serial` 为专用 USB 设备号。在同目录生成仅供回环地址使用的 TLS 私钥 `bridge.key` 和证书 `bridge.crt`（包含 IP SAN 127.0.0.1），私钥权限设为 0600。仓库变量 `OPERATOR_DAILY_CERT` 保存公开证书 PEM，证书过期前同步轮换。宿主机取 GitHub 公钥验证短期令牌，限制仓库、工作流、事件、main 分支和本次请求。发布由 Actions 使用短期令牌完成。
4. 由宿主机用户进程管理器运行 `bash worker/scripts/operator_daily/serve.sh`，脚本使用 flock 防止多实例。手动试跑一个算子并检查结果，再开启定时开关。

维护者可按 Actions 运行编号和尝试次数在采集机 `results/<run>-<attempt>.log` 和同名子目录查看每个规格的日志。目录中的设备日志不公开。任务完成后释放转发并清理本轮容器和临时编译目录。
