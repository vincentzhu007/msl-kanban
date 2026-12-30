# 算子性能 Daily

[Daily operator evaluations](https://github.com/vincentzhu007/msl-kanban/actions/workflows/daily-operators.yml) 在北京时间 04:00 触发。与 03:00 的模型评测共用 dog Runner。排队和设备等待会推迟实际测量。两个开关 `DAILY_ENABLED` 和 `OPERATOR_DAILY_ENABLED` 均为 `true` 时才自动运行。只关闭后者即可暂停算子评测。

## 手动补测

在 Actions 的 **Daily operator evaluations → Run workflow** 选择 main。日期留空表示北京时间当天，也可指定 `YYYYMMDD`。可以选单个算子或 `all`。同一日期、提交和包 SHA-256 已有完整 PipeSim 记录时跳过发布。只有 CAModel 历史记录的包允许补测。勾选 `force` 会保留原记录并另存一次复测。无官方包时显示 `NO_BUILD`，待构建发布后按原日期补测。

看板横轴采用包发布日期。实测时间另存为 `measured_start` 和 `measured_date`。在[算子性能](https://msl-kanban.pages.dev/operators)选择版本和规格即可查看 SDK 耗时、RunSync、带宽、Perfetto 及原始 VCD。

## 测量范围与发布

- 首期为 Kirin 9030 上的 13 个算子、47 个模型规格。取首批 Daily 的规格说明与 pytest 节点，再与 `models.json` 核对。历史耗时和波形不参与新测量。只跑模型关联用例，不自动扩展至其他平台。
- 优先复用模型 Daily 的 Runner 缓存和检出脚本。目标提交不完整时最多尝试一次 45 秒的 Git 拉取。若拉取失败或缺少已核验的检出脚本，使用 GitHub Git Data API 读取本次触发提交的文件树，在独立临时目录中按对象 ID 复用或下载 Python 脚本、索引、模型定义与运行记录。跳过历史流水附件。更新 `snapshot.py` 或检出脚本后需同步更新工作流内对应的 SHA-256。
- 复用模型 Daily 的发现和下载逻辑。校验官方 Linux x64 压缩包及内含的算子安装包。每轮在新容器安装并逐文件核对，重新生成 OMC。测试驱动只负责生成输入、运行和校验，不编译替代算子。
- 只使用指定的 9030 USB 设备。连续空闲 60 秒才运行，最多等待 90 分钟。其他任务已占用 BinRunner 转发或正在推理时等待，不重启应用、不替换已有转发。运行期间若失去独占则停止该轮发布。
- 每个规格用 BinRunner EXTREME 预热 3 次、实测 10 次。目标 NPU 节点的 SDK 耗时和整图 RunSync 墙钟均为微秒。pytest 返回成功、JUnit 通过且采样完整才接收。
- PipeSim 使用实测 OMC 的链接后 ELF、序列化 tiling、入口、核数和输入，调用 CANN 9.2 配套 llvm-objdump。只运行 9030 二进制前端。无法解析时报告失败，不改用本地算子源码或 CAModel。
- 同一算子缺少任何规格时，该组不发布。其他完整组可发布，任务会报告失败和缺项。沿用模型 Daily 的 Git Data API 发布方式，单独上传并校验压缩波形，再将索引、运行 JSON 和波形引用合为一次提交。若 main 有并发更新，基于最新版本重建索引，复用已上传的波形，禁止强推。发布后沿用现有静态网站部署流程。

## 流水和利用率

在运行详情选择 **执行 + 等待**、**仅执行** 或 **指令时间线 · PC**。SERVICE 和 WAIT 是 PipeSim 预测的流水执行与等待区间。点击指令可查看发射、开始和结束周期。VCD 使用相同区间。横轴换算为每微秒 1,200 个模拟周期，不含启动时间。历史 CAModel 文件仍按原来的 BUSY、pop、retire 显示。

Perfetto 以纳秒显示波形。导出时先将起止周期分别换算到整纳秒，再计算显示时长。两端落在同一纳秒的指令显示为瞬时事件。精确周期保留在事件参数和 VCD 中。含排序指令的流水会标注当前版本采用通用向量时序估算的限制。

短任务展示完整波形。长任务最多归档前 32,000 个周期，二进制前端最多采集 8,192 个事件。截断时只展示到最后已知发射点，避免把排空尾巴计入。如果同一事件 ID 在回收前重复 SET，保留首次重叠之前的可解释区间，并在页面标明原因。仿真数据不参与耗时和利用率统计。

- 有效带宽利用率为各算子必要的 GM 读写字节数除以 SDK 节点耗时和单向参考带宽。9030 连续读 68.04 GB/s、连续写 62.12 GB/s，以 68 GB/s 为 100%。9050 采用 72 GB/s。历史趋势按同一分母重算，保留原始耗时。
- 有效算力利用率为 2MNK ÷（SDK 耗时 µs × 10⁶ × 参考 TOPS）。仅对有可比指令实测值的 S8S8、S8S4 直接矩阵投影显示。9030 单核均采用 9.83 TOPS。9050 采用四核 S8S8 81.92、S8S4 163.84 TOPS。分块、类型和实际核数会影响可达吞吐。
- [9030 实测与计算示例](https://gitcode.com/mindspore/mslite_internal/issues/62#note_215222004)和 [9050 参考数据](https://gitcode.com/mindspore/mslite_internal/issues/62)给出标定条件。这些是有效工作量与微基准之比，不能代替硬件活动计数。

## 采集机部署

GitHub Runner 只负责调度与发布。宿主机采集服务监听 `127.0.0.1:28739`，通过 TLS 接收固定参数，并用 [GitHub Actions OIDC](https://docs.github.com/en/actions/reference/security/oidc) 校验请求身份，不提供执行任意命令或上传脚本的入口。Runner 沿用 host 网络，无需 Docker socket。更新采集脚本后，在无活动任务时单独部署审核过的副本。服务不自动执行远端提交的代码。

1. 在采集账户的私有目录建立 `worker/`、`results/`。将此仓库的 `scripts/` 和 `kanban/operator-data/` 放入 worker。后者只需要 models.json 和初始 20261206 的 9030 规格记录。使用 Python 3.10 以上、PyJWT（含 cryptography）、curl、hdc、已签名的 BinRunner 1.5.x 和已核验的 kirin-ddk。镜像摘要见 common.py。
2. 在 mslite_internal 的模型 UT 版本导出以下测试驱动。校验摘要必须与 common.py 一致。驱动包仅保存在采集机。

```bash
git archive --format=tar.gz -o driver.tar.gz a50e803363ad2544426257b0588d89bc5667235b \
  tests mslite_internal/torch_plugins pyproject.toml
sha256sum driver.tar.gz
```

3. 准备经审核且支持 L311 链接后 ELF 的 PipeSim 代码。以下命令只修改临时副本，给长任务增加事件数上限，并允许在窗口结束时保留尚无消费者的同步事件。保存生成的 tar，SHA-256 必须与 common.py 的 PIPESIM_SHA256 相符。更换快照时连同回放验证和部署一起更新，不能仅更改哈希。

```bash
python3 scripts/operator_daily/prepare_pipesim.py /path/to/lite-pipesim /private/pipesim.tar
```

4. 在私有目录保存 `local.json`，字段 `driver`、`pipesim` 分别为驱动包和 PipeSim tar 的绝对路径，`serial` 为专用 USB 设备号。在同目录生成仅供回环地址使用的 TLS 私钥 `bridge.key` 和证书 `bridge.crt`（包含 IP SAN 127.0.0.1），私钥权限设为 0600。仓库变量 `OPERATOR_DAILY_CERT` 保存公开证书 PEM，证书过期前同步轮换。宿主机取 GitHub 公钥验证短期令牌，限制仓库、工作流、事件、main 分支和本次请求。发布由 Actions 使用短期令牌完成。
5. 由宿主机用户进程管理器运行 `bash worker/scripts/operator_daily/serve.sh`，脚本使用 flock 防止多实例。手动试跑一个算子并检查结果，再开启定时开关。

维护者可按 Actions 运行编号和尝试次数在采集机 `results/<run>-<attempt>.log` 和同名子目录查看每个规格的日志。目录中的设备日志不公开。任务完成后释放转发并清理本轮容器和临时编译目录。
