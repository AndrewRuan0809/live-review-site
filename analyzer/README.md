# 直播复盘一键分析引擎（Windows / Mac / Linux 通用）

零开发基础也能用：把新直播录屏放进 `input/` 文件夹，双击启动脚本，自动完成「语音转写 + 在线/下单 OCR + 人脸微笑与声学 + 12 锚点话术 + 打光 v2.1 测光 + 540p 网页视频压缩 + 自动合并到网站」。

---

## 一、3 步上手（0 基础版）

1. **放视频**：把新录好的直播视频（`.MP4` / `.MOV`）放进本目录的 `input/` 文件夹（视频已被 `.gitignore` 屏蔽，绝不会误传 GitHub）。
2. **双击运行**（首次运行会自动安装依赖，耗时约 1～2 分钟，之后每次秒启动）：
   - **Windows 电脑**：直接双击 **`双击运行分析.bat`**（也可把 MP4 直接拖到该图标上）；
   - **Mac 电脑**：直接双击 **`双击运行分析.command`**。
3. **发布上线（30 秒刷新全员网站）**：
   - 把 `output_videos/` 里自动压好的小视频拖进网站上传页 `https://www.thulivescope.cn/upload.html`（目标目录选 **`videos/`**）；
   - 打开 **GitHub Desktop**，点击 **Commit → Push**，30 秒后全员刷新 `https://www.thulivescope.cn` 即可看到最新场次！

---

## 二、可选加速与 DeepSeek 智能增强（不配也能 100% 免费离线跑！）

如果想让轻薄本转写更快，或者接入 **DeepSeek API** 升级「开播前 4 句话」和诊断文案：
1. 复制本目录的 `.env.example`，重命名为 **`.env`**；
2. 按里面的中文注释填入 `DEEPSEEK_API_KEY` 或云端语音 API 密钥即可（`.env` 已被 `.gitignore` 自动屏蔽，不会泄露到 GitHub）。
