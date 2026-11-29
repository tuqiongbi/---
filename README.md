# 随手拍 · 工地隐患巡查

巡查员用手机或电脑提交现场照片，系统按题内十类隐患识别、检索规范、独立复看并给出整改建议。专职安全员对照原图复核后签发工单。默认识别与复看均使用 Ollama 的 `qwen2.5vl:3b`。开发工具为 ChatGPT Codex。

## 启动

本机需要 Docker Desktop（或已启动的 Docker Engine、Compose v2 与 Buildx）、Python 3.9+ 和 OpenSSL。Mac 可直接运行下列命令，Linux 可用相同脚本。首次需联网获取镜像和模型。在装有旧版本的机器上，直接进入原项目目录执行，沿用已有的 `secrets/` 和 Docker 数据卷。

```sh
./启动巡查.command
```

打开 <https://localhost:8443>。浏览器首次会提示本机自签证书，请核对地址为 localhost 后继续。两个固定试用账号均属于「本机项目」。在网页登录页输入账号及密码。点击页面顶部「退出登录」会撤销当前会话并返回登录页，可在同一窗口切换角色。需要同时查看两种视角时，可以分别使用普通窗口和无痕窗口。

| 角色 | 用户名 | 密码 | 可见范围 |
|---|---|---|---|
| 巡查员 | `inspector` | `Inspect-Local-2026` | 自己的上报、处理状态和正式结果 |
| 专职安全员 | `officer` | `Review-Local-2026` | 本项目的工单、原图、AI 审核轨迹及签发操作 |

首次启动会生成本机证书和服务内部凭据、构建应用镜像、拉取缺失的模型、初始化数据库及私有证据桶，并同步上表的角色。以后再运行同一条命令即可启动或恢复服务。未变更的应用镜像、已安装的模型和服务凭据会复用。重启后可以继续处理原工单。

### 启动脚本的职责与历史数据

`启动巡查.command` 负责准备运行依赖、同步账号、启动服务并等待就绪。它不会上传样例照片、执行评测、签发工单或生成演示录屏。首次使用全新数据库时工单列表为空。以同一 Compose 项目再次启动会沿用 PostgreSQL 和证据存储卷，过去试用、录屏或人工上报产生的工单及审核意见会继续显示。

若要从空列表进行独立试用，可在原目录运行 `COMPOSE_PROJECT_NAME=inspection-review HTTPS_PORT=8444 ./启动巡查.command`，打开 <https://127.0.0.1:8444>。选择尚未使用过的项目名才能得到全新的卷。同一项目名重复启动会继续保留该环境的记录。本机模型也使用独立卷，首次可能需要重新下载。

查看运行状态用 `docker compose ps`，排查启动失败用 `docker compose logs --tail 80 migrate objects-init worker gateway`。暂停全部服务可运行 `docker compose --profile local-model stop`，再次运行启动脚本恢复。迁移目录或备份时，请一并保留数据库、证据卷和配套的 `secrets/`。

## 试用顺序

1. 巡查员在「现场巡查」选择照片或拍照提交，记下巡查编号。在「我的上报」查看进度。模型完成后，页面显示等待安全员复核。
2. 专职安全员在「项目工单」打开同一编号，在「审核过程」查看识别、独立复看和争议处理。对照原图逐项保留、排除或修正场景。发现漏检可用「补录漏检隐患」填入类型、位置和可见证据。
3. 安全员确认后，有隐患的单据进入「待整改」。巡查员重新打开同一编号，可查看正式结论、依据、责任岗位和截止时间。安全员确认无隐患时，上报人看到「未发现隐患」。
4. 有隐患时，可上传整改照片和说明。安全员可以通过并闭环，或退回继续整改。在「规范问答」可选择业务规则问答或检索原文。

## 运行配置

- 默认网关仅绑定 `127.0.0.1:8443`。固定账号的密码校验文件与项目角色清单位于 `deploy/local/`。应用按数据库中的账号归属授权。对外部署请替换为自己的密码文件、角色清单和受信证书，并通过 `.env` 配置 `INSPECTION_USERS_FILE` 与 `INSPECTION_MEMBERSHIPS_FILE`。清单是本次部署的完整授权名单，移除成员后重新执行启动脚本以撤销权限；更改自定义密码文件后用 `docker compose up -d --force-recreate --no-deps gateway` 重新加载文件挂载。
- 默认推理副本最长边 672 像素，复核与归档使用最长边 1800 像素的清洗图。`VISION_MAX_SIDE=0` 可用归档分辨率推理。已完成的 21 图本机测量中，完整 AI 审核平均 217 秒；上传获取编号后可关闭页面等待。
- 接入可看图的外部模型时，先运行 `python3 scripts/local_setup.py` 生成内部凭据，再在本机 `secrets/model_key` 写入模型密钥，并在 `.env` 设置 HTTPS 的 `VISION_BASE_URL`、`VISION_MODEL` 和 `LOCAL_INFERENCE=0`；`REVIEW_MODEL` 可单独指定。然后仍运行同一个启动脚本。模型密钥只提供给推理进程。
- `data/` 包含运行所需的类型清单和条款索引。规则明确计算隐患等级、责任岗位及期限，审核模型读取引用原文。开放查询使用中文 BM25。扩充共享规范时需提供原版三份文件于 `题目材料/知识库/`，安装 PyMuPDF 后运行 `python3 scripts/index_docs.py --extra-dir /路径/补充规范`，再运行启动脚本。题内条款和数值为虚构制度。

浏览器会话由 PostgreSQL 保存，8 小时到期，退出时立即撤销。命令行调用原有 `/api/` 接口仍可使用 HTTPS Basic 认证。

## 架构与评测

NGINX 负责 HTTPS 和身份认证，API 在 PostgreSQL 事务中受理照片和任务，推理 worker 独立领取任务，归档进程将图片写入私有 S3 兼容存储。数据库租约和提交唯一键用于处理重试及并发。部署规模和吞吐假设见 [容量与部署](CAPACITY.md)。

题目要求的评测器是独立入口。复测时由题目持有人将原始 `测试图片/`、`评测/` 放入 `题目材料/`，并另备核验过的无隐患照片。下面的命令在服务已启动后执行，结果写入当前目录下的 `results/`。

```sh
mkdir -p results
docker compose run --rm --no-deps \
  -v "$PWD/scripts/evaluate.py:/srv/scripts/evaluate.py:ro" \
  -v "$PWD/题目材料:/srv/题目材料:ro" \
  -v "$PWD/results:/srv/results" \
  -v "/绝对路径/合规照片:/negatives:ro" \
  worker python scripts/evaluate.py --vision --negatives /negatives --output /srv/results/vision.json
```

评测对比同一次首轮识别与加入审核后的结果，报告各类查准率、查全率、负例误报率、命中后的等级准确率、模型调用次数和耗时。复测仅业务规则与问答时可省略 `--vision`、`--negatives` 和负例目录挂载。
