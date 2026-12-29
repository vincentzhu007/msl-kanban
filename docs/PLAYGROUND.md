# 模型 Playground

从看板顶部进入 Playground。网页和命令行共用 dog 上的 mslite-serve。手机持有模型权重并执行推理，访问者只需浏览器或 HTTP 客户端。

| 入口 | 用户操作 | 真机路径 |
|---|---|---|
| 模型对话 | 选择已登记模型、发送多轮文本 | dog 渲染 Qwen ChatML，BinRunner 启动手机上的 mslite-generate，Lite LLM 回调返回生成内容 |
| API 调用 | 复制当前模型的 curl 示例，或配置 OpenAI 客户端的 base_url | GET /v1/models 和 POST /v1/chat/completions |
| 真机 App | 进入设备、点击、拖动、通过屏幕键盘输入、释放设备 | dog 启动指定 Ability，循环获取截图，并将浏览器坐标换算为 UITest 点击或滑动 |

## 在 dog 上启动

使用与部署模型匹配的 OHOS Lite LLM 包。以下命令从仓库根目录运行。DEVICE、BR_PORT、BINRUNNER 和 MODEL_PATH 取自设备 environment，MODEL_PATH 使用手机端的 @/bin/ 路径。RUNTIME 指向包含 include 和 lib 的解压目录，NATIVE 指向 OHOS SDK 的 native 目录。

```sh
"$NATIVE/llvm/bin/clang++" --target=aarch64-linux-ohos --sysroot="$NATIVE/sysroot" \
  -std=c++17 -O2 -static-libstdc++ -I "$RUNTIME/include" scripts/playground/generate.cc \
  -Wl,--whole-archive "$RUNTIME/lib/libmindspore-lite-llm.a" -Wl,--no-whole-archive \
  -ldl -pthread -o /tmp/mslite-generate
(cd "$BINRUNNER" && python3 -m binrunner -t "$DEVICE" -p "$BR_PORT" push /tmp/mslite-generate)
scripts/playground/mslite-serve --device "$DEVICE" --port "$BR_PORT" --binrunner "$BINRUNNER" \
  --model-id Qwen3-4B --model-path "$MODEL_PATH" --context 2048
```

在本机运行 `ssh -L 18081:127.0.0.1:8081 dog -N`，打开 `http://127.0.0.1:18081/playground.html`。页面自动加载部署模型，默认选中第一项。模型列表展示服务的启动配置，首次聊天会实际加载权重。

```sh
curl http://127.0.0.1:18081/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"Qwen3-4B","messages":[{"role":"user","content":"用一句话解释 KV Cache。"}],"max_tokens":128}'
```

远程用户可经 HTTPS 反向代理访问该服务。若现有网关设置了 MSLITE_API_KEY，由受信反向代理注入 Authorization 请求头。若沿用 Vercel 静态页面，需由部署方将同源 /v1/* 与 /device/* 路由到可达的 dog 网关，保留 X-Device-Session 请求头。仓库的默认静态构建只发布界面。聊天网关固定监听 dog 回环地址，每个进程服务一台手机、一个模型，并发请求返回 429。使用同一台手机的 daily 评测应安排在其他时段。

## 手机类型

页面默认选择 Mate 80 Pro（kirin9030），也可切换为 Mate 70 Pro（kirin9202）。浏览器通过 X-Phone-Type 请求头指定手机，切换后重新读取该机型的模型列表。投屏期间先释放设备即可切换。

同时接入两台手机时，在 dog 上分别启动两个服务实例，指定各自的设备、模型路径、投屏设备以及监听端口。为第二个实例传入 `--phone-type mate70-pro --listen-port 8082`。在现有同源反向代理中按下表转发 /v1/* 和 /device/*，保留 X-Phone-Type 和 X-Device-Session 请求头。

| X-Phone-Type | dog 目标实例 |
|---|---|
| mate80-pro 或省略 | 127.0.0.1:8081 |
| mate70-pro | 127.0.0.1:8082 |

## 真机 App

在 dog 上用 hdc 确认专用体验设备在线，并安装待体验的 HAP。启动服务时追加以下参数，bundle 和 ability 取自应用的 module.json5。

```sh
--screen-device "$DEMO_DEVICE" --bundle "$APP_BUNDLE" --ability "$APP_ABILITY"
```

首次进入会拉起指定 App 并分配独占会话。网页收到上一张截图后间隔约 900 ms 请求下一张，实际帧率受截屏与传输耗时影响。切换入口或点击释放会结束会话，关闭页面后租约在最后一次成功操作后 60 秒到期。此模式允许操作整台设备，适用于受信测试者及无个人数据的专用手机。启动 Ability 会保留应用已有状态。对外开放前需在设备侧限制离开体验 App，并在访客交接时清理历史会话。

高级版体验 App 的首屏建议直接展示部署模型和输入框，用户可点示例问题或通过软键盘输入。点发送后，App 在手机内调用 Lite LLM，逐步展示输出，完成后给出实测首 token 时延和生成速度。当前网关可连接已安装的 App，专属 HAP、视频流及访客数据重置属于后续开发。

## 接口范围和真机验收

- 文本接口支持 system、user、assistant 多轮消息，采用 Qwen ChatML 与 Qwen3 非思考模式采样（temperature 0.7、top-p 0.8、top-k 20）。单次输出上限为 1024 token。配置 `--tokenizer` 后按模型 tokenizer 计算输入长度，并根据剩余上下文自动缩减输出预算。未配置 tokenizer 时采用 UTF-8 字节数保守估算。
- 每次请求独立加载模型并收集完整结果。首版尚未提供 SSE、工具调用和常驻模型。参考接口为 [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)。
- 在目标机上发送两轮中文问答，核对第二轮能使用前文；以 max_tokens=1 验证截断原因；拔掉设备后核对 503，再恢复连接重试。
- 打开 App 后点击输入框，用屏幕键盘输入并提交，拖动查看输出。用第二个浏览器验证占用提示、手动释放和过期回收，并核对旋转后触点映射。
- 本地接口测试用替身替代 BinRunner 与 HDC。运行 `python3 -m unittest discover -s tests -p test_playground.py`。物理设备的推理质量、模型加载时延和投屏手感需要在 dog 上验收。

## 公网连接

浏览器通过 `wss://msl-kanban.pages.dev/api/playground/playground` 访问模型。Cloudflare Pages Function 将连接转发给同一账户的 Worker。dog 上的 `msl-playground-cf-relay` 容器向 Pages 的 `/api/playground/connect` 发起出站连接，随后按请求连接本机 `127.0.0.1:18083` 中继。两端都使用固定地址。模型清单、加载状态和流式回复仍由 dog 返回。

连接器使用独立的 `CONNECTOR_KEY`，由 Worker Secret 和 dog 上权限为 0600 的环境文件保存。不要把它放进前端、仓库或构建上下文。网页只允许两个原有看板的 Origin。当前文本体验仍是公开的，Origin 校验不提供账号认证。设备操作继续由 dog 检查邀请码。

Worker 配置、Dockerfile 和连接器在 `infra/playground-relay`。GitHub 推送会发布 Pages 网页及 Function；修改独立 Worker 需要在其目录运行 `wrangler deploy`。容器使用主机网络访问本机中继，设置 `--restart unless-stopped` 后可自动重连。排障时先检查容器日志是否出现 `Cloudflare connector online`，再从主站请求模型列表并实际发送一条短消息。单独打开 WebSocket 地址获得 HTTP 426 是预期行为。

Qwen3 服务使用与模型匹配的 tokenizer：安装 `tokenizers==0.22.2`，启动时传入 `--tokenizer /path/to/Qwen3-0.6B/tokenizer.json`。

## Qwen3.5 临时常驻服务（2026-11-25）

Playground 的 Qwen3.5 入口提供“加载模型／卸载模型”和“停止生成”。加载后保留手机模型句柄，后续请求重置生成状态并复用模型。停止请求使用随机请求 ID，只取消对应生成；优先调用 `MSLLMAbort`，超过约 3 秒仍未退出则终止 BinRunner 并卸载模型。取消加载同样会释放设备。其他模型目前仍按请求加载。

`qwen35-preview.py` 提供 `/v1/model/load`、`/v1/model/status`、`/v1/model/unload` 和 `/v1/chat/cancel`，经共享 WebSocket 接口供 Cloudflare 与 Vercel 使用。生成时携带 `request_id`（32 位随机十六进制字符串）。停止不会清空聊天记录；网页保留已显示的内容。

常驻程序通过 `experimental/build_qwen35_resident.py` 构建，依赖已验证的 S2 后端归档。手机仅监听回环端口 18947，dog 通过 HDC 的 28947 端口转发访问；避免占用已有手机转发端口。模型加载耗时与 Prefill / Decode 指标分别展示。性能计时不包含模型加载。

本次临时服务部署到 dog 的 `/var/tmp/msl-kanban-playground-20261125`，运行日志也写入该目录；`/home` 分区已满，需要单独维护磁盘容量。现有模型与 BinRunner 路径保持原位置。常驻模型持有 3001 设备租约，卸载后释放；服务重启或手机应用退出后需重新加载。


### 3001 专用与对话恢复

3001 暂时专供 Playground，不在同一手机并行启动 FLUX 或其他 BinRunner 任务。设备租约只能协调遵守租约的调用方，绕过租约启动的任务仍会重启应用并中断服务。

Qwen3.5 临时常驻程序使用真实的 system/user/assistant 消息角色构造多轮模板，剔除历史回答中的思考区段与性能附注；仅包含未完成思考的轮次不重放。当前运行库的模板接口固定 `add_generation_prompt=false`，服务在完整消息之后追加官方非思考回答前缀，不截断已有 assistant 历史。默认直接回答，采样使用 temperature=0.7、top_p=0.8、top_k=20、presence_penalty=1.5、repetition_penalty=1.0，输出上限 1024 tokens。参数来源：[Qwen3.5-35B-A3B 模型说明](https://huggingface.co/Qwen/Qwen3.5-35B-A3B)。

加载超时仅适用于首次加载阶段。模型就绪后暂时断联显示“模型连接异常／重试连接”；进程退出则提示连接断开并允许重新加载，不再按原加载时间误判为超时并强制卸载。

手机模型端口已消失而 BinRunner 等待进程尚未退出时，服务通过手机侧监听端口确认退出，仅清理自身的 dog 等待进程和租约，返回“模型服务已退出，请重新加载”。HDC 探测失败视为状态未知，不据此卸载模型；转发丢失时先尝试恢复转发。网页“重试连接”确认模型已退出后直接进入加载流程。

### 换机后恢复真机推理（2026-12-03）

dog 接入两台 Mate 80 Pro。按设备分别启动 8081 和 8083 服务，两个进程共用 Daily 的设备租约目录。

| 接口 | 模型 | HDC 目标 | BinRunner 主机端口 | 手机端部署 |
|---|---|---|---|---|
| 8081 | Qwen3-0.6B | `127.0.0.1:3001` | 18946 | `@/bin/mslite-generate`，`@/daily-qwen3-06b-msl-s16s4-kirin9030.msl` |
| 8083 | Qwen3.5-35B-A3B | `127.0.0.1:3000` | 18934 | `hf-q35-kanban-resident-v17p`，整图、基础包及配套权重位于 `@/data/storage/el2/base/haps/entry/files/bin/` |

8081 的启动参数使用 `--device 127.0.0.1:3001 --port 18946 --model-path @/daily-qwen3-06b-msl-s16s4-kirin9030.msl`。8083 的 `qwen35-preview.py` 默认使用上表配置，也可通过 `PLAYGROUND_HDC_TARGET` 和 `PLAYGROUND_BINRUNNER_PORT` 覆盖。公开模型 ID 中的 `3001` 是兼容旧客户端的历史别名。常驻服务持有实际目标设备的租约。

换机时先确认 `hdc list targets` 的型号和固件，并核对 `hdc fport ls` 中本地 28947 到手机 18947 的归属。当前 3001 的第三方 NNRT 内存配额为 1.6 GiB，现有 35B 程序加载专家权重缓冲区时会失败。当前 3000 的配额为 3.5 GiB。恢复后在 Pages 依次验证 35B 的加载、流式聊天和卸载，以及常驻期间另一台手机的 0.6B 聊天。

## Qwen3.5-35B-A3B · 麒麟 9050 Pro

[9050 Pro 在线对话](https://msl-kanban.pages.dev/playground?phone=kirin9050-pro) 使用 v100 发布目录 `/opt/qwen35-35b-a3b-kirin9050pro` 中的 S16S2 G128、完整 Top-8、DFlash v6 版本。网关按 ChatML 拼接多轮历史，追加直接回答前缀，以原始文本文件传给程序。每轮按完整历史预填充，最多输入 8,192 个 token（含模板），网页最多输出 1,024 个。回复下方显示本轮的设备统计，只有首个输出 token 时没有 Decode 速度。

### 在线发布件

| 文件 | SHA-256 |
|---|---|
| q35-55d63f2a0efe41 | `55d63f2a0efe41b9b456f5c10fb2535aec45683085dc5574057b02f53843b663` |
| q35-8k-258aa99209.msl | `258aa99209ef82d2e6fc0972e648f0825df81d7e15d7d13ad36c28a87e4fb680` |
| tokenizer.json | `5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42` |

在线网关使用 `--split-native-cache` 保留发布件默认的专家缓存策略。请勿混用旧版 `9efd94b7f9` 的图。

### 2026-12-28 历史评测版本（使用 --mmap-misses）

| 文件 | SHA-256 |
|---|---|
| split-long 可执行文件 | `f13b793eb585cabbaf2616fbf3c9994fdd4f054961567153ca60818944c0dec6` |
| 含 15 个补齐状态的 MSL | `553adc29253115203139e912ccd99f96a4d2487aaad039459ffb81a782f92bf9` |
| 主机 tokenizer.json | `5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42` |

卡片的快速排序记录取自该版本的 demo.raw，其余九条取自同版 validation.csv 中的 new-* 校验运行。加载时间来自 build_ms，预填充时间来自 prefill_step_ms。解码速率按首个 token 之后的间隔数除以总解码秒数计算，包含首次解码间隔。校验运行开启跟踪。实测记录与实时对话分开展示。在线回复末尾的 metrics 单独传输，后续请求只重放文本。

### 启动真机网关

在连接 CMM-AL10 的主机上确认 HDC 目标、BinRunner 端口归属和上述文件。实测使用 CLI 1.4.1、HAP 1.5.0，要求 HDC 可通过 `-b com.example.binrunner` 传输和删除应用文件。给该设备配置共用的租约目录。网关将完整提示词写入随机命名的文件，传输后核对 SHA-256，结束后删除。

```sh
export OHOS_HDC_SERVER_PORT="$HDC_PORT"
hdc -s "127.0.0.1:$HDC_PORT" -t "$DEVICE" fport ls
br -t "$DEVICE" -p "$BR_PORT" version
scripts/playground/mslite-serve --listen-port 18095 \
  --phone-type kirin9050-pro --device "$DEVICE" --port "$BR_PORT" \
  --binrunner "$BINRUNNER" --lease-dir "$LEASE_DIR" \
  --model-id Qwen3.5-35B-A3B --model-path "$MODEL_PATH" \
  --split-long-runner "$RUNNER" --split-native-cache --tokenizer "$TOKENIZER"
```

`RUNNER` 使用手机上的 `bin/程序名`，`MODEL_PATH` 使用 `@/bin/目录/模型.msl`。在主机上打开 `http://127.0.0.1:18095/playground.html?phone=kirin9050-pro` 可直接测试。验收时检查流结束标记和 metrics 中的实际输入、物理行数及耗时。

### 模型与专家预加载

Pages 仅发布网页。要在真机上启用预加载和实时内存，设备主机也需要更新 9050 Pro 的程序、网关和专用中继。原有的共享连接器及 Cloudflare 路由可继续使用。请先确认设备空闲并取得共用租约。

1. 复制 v100 发布件对应的 `lite_llm` 源码目录。该版本的基础提交为 `855ab0c6b23d39aff6f4e2e7301fb8f1c8ea430d`，已应用发布时的运行时补丁。使用同一份工具链、securec 和 SiLU 表。只编译手机程序，继续使用上表的 MSL 和 tokenizer。
2. 在仓库根目录执行以下命令。将 `LITE_COPY` 指向复制后的目录，`OUT` 指向独立构建目录。示例中的上传路径按程序内容命名，保留原程序以便回退。

```sh
PATCH="$PWD/scripts/playground/experimental/qwen35-v100-preload.patch"
(cd "$LITE_COPY" && git apply --check "$PATCH" && git apply "$PATCH")
mslite-env python "$LITE_COPY/tools/qwen35_moe/build.py" "$OUT" \
  --securec "$SECUREC" --silu-dir "$SILU_DIR" -j 10
SHA=$(sha256sum "$OUT/qwen35" | cut -d' ' -f1)
NAME="qpg$(printf %.16s "$SHA")"
BIN=data/storage/el2/base/haps/entry/files/bin
hdc -t "$DEVICE" file send -b com.example.binrunner "$OUT/qwen35" "$BIN/$NAME"
hdc -t "$DEVICE" shell -b com.example.binrunner "cd $BIN && sha256sum $NAME"
printf '%s  %s\n' "$SHA" "$NAME"
```

3. 核对两端 SHA-256。本次 9050 Pro 验证的构建为 `4cd3d65a4b778b6c06826a718161921f371e11b30561f674cdcf390a9cc22a81`。设置 `RUNNER="bin/$NAME"`，在上节网关命令中保留 `--split-native-cache` 并追加 `--split-preload`。重启网关和专用中继，沿用各自的端口及环境。回退时换回原程序，移除 `--split-preload`。
4. 检查 `GET /v1/models` 返回的模型同时包含 `preload: true` 和 `memory: true`。在 9050 Pro 页面检查就绪状态、首轮生成时的 RSS 曲线、下一轮预加载和历史问答。旧网关继续按需加载，页面只展示明确标注的 v100 真机样例及本轮可用耗时。

网页进入对话或每轮成功结束后调用 `POST /v1/model/load`，仅传模型名和下一轮的规格提示 `blocks`。0 表示紧凑图，1 到 8 表示长图的 S1024 块数。网关根据上轮输入、输出和 32 个 token 的预留量预测，发送后按实际分词数和输出上限校验。规格不匹配、超过 4,096 且对齐 1,024 的输入或超时均走原有按需加载路径，保留全部历史。预加载过程不执行虚拟对话。等待期间可直接发送。一次最多有一个待用进程，原生进程就绪后等待 90 秒，网关预留 10 秒传输时间。解码会回收预填充缓冲区，所以每个进程只接收一个请求，不跨轮复用 KV。

发布件的 `StreamExpertEngine` 按原有热度顺序加载前两层、各层热专家和选定层的其余专家。编译阶段调用 `retiring.Prime()` 检查并刷新文件页，随后预热驻留的预填充会话。就绪信息使用实际加载的专家记录数及刷新后的缺页字节数。紧凑图实测 6,400 条，长图 5,632 条。刷新结果是当时的采样，系统仍可能回收文件页。

运行时约每 400 毫秒及阶段切换时读取手机进程的 `VmRSS` 和 `VmHWM`，按 KiB 返回。共享缓冲区按预填充和解码实际复用的 mem 张量字节数统计，与 RSS 可能重叠。两项均不能代表整机占用。SSE 通过独立 `memory` 事件传递采样，传输可能合并多个样本。页面显示的首段等待从点击发送起算，包含网络和未完成的准备时间。设备的预加载耗时可能与用户输入重叠，不能再次加到首段等待时间上。

### 接入公网

dog 的 9050 Pro 网关监听回环端口 18095。专用中继设置 `PLAYGROUND_QWEN35_SPLIT_PORT=18095` 和 `PLAYGROUND_RELAY_PORT=18096`，共享连接器设置 `PLAYGROUND_SPLIT_RELAY_PORT=18096`，按 phone 字段将 9050 Pro 请求发给专用中继。其他机型仍走原有的 18083。独立中继未就绪时，Pages 会在建立访客连接时尝试原有中继。已发送的请求不会重试。

当 9050 Pro 与 dog 位于不同主机时，可通过独立的出站连接接入 Pages。原有 dog 中继及其密钥保持不变。首次部署时在 `infra/playground-relay` 目录使用同一份 Worker 代码创建独立实例。为新实例单独设置随机的 `CONNECTOR_KEY`，并将相同的值保存在设备主机的受保护环境文件中。

```sh
wrangler deploy --name msl-kanban-playground-9050
wrangler secret put CONNECTOR_KEY --name msl-kanban-playground-9050
```

在设备主机上安装 `websockets==15.0.1`，从仓库根目录分别启动以下两个进程。只给连接器进程设置上述 `CONNECTOR_KEY`。

```sh
PLAYGROUND_QWEN35_SPLIT_PORT=18095 python3 scripts/playground/temporary_ws_relay.py
PLAYGROUND_PHONE=kirin9050-pro python3 infra/playground-relay/connector.py
```

连接器访问 `/api/playground/connect-9050`，网页访问 `/api/playground/playground-9050`。网关与中继只监听本机回环地址。确认日志显示 `Cloudflare connector online` 后，从公网入口验证模型选择、流式回复、第二轮对话和停止生成。公网文本请求向访客开放，避免提交敏感信息。
