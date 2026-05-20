# feishutool / lark-doc-dl

飞书文档下载器。基于 `lark-cli` 封装一个 PySide6 桌面 GUI，用于搜索、浏览并导出飞书文档到本地，支持单文档导出、批量导出，以及递归导出 Wiki 子页面。

## 功能

- 连接飞书账号并检查 `lark-cli` 用户认证状态
- 搜索飞书文档并加入导出列表
- 导出文档为 Markdown、PDF、DOCX、XLSX、CSV 等格式
- 递归导出本地 Markdown 中引用的飞书链接
- 递归导出飞书 URL 对应 Wiki 页面及其子页面
- 生成递归导出报告 `recursive_export_report.md`

## 环境要求

- Python 3.11+
- Node.js / npm
- `lark-cli`

安装 `lark-cli`：

```bash
npm install -g @larksuite/cli
```

首次使用前请完成 `lark-cli` 配置和登录。也可以通过 GUI 中的“连接飞书”入口触发授权流程。

## 安装依赖

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

或直接安装项目：

```bash
pip install -e .
```

## 启动

Windows 下可直接运行：

```bat
start.bat
```

也可以使用 Python 模块启动：

```bash
set PYTHONPATH=src
python -m lark_doc_dl.gui_main
```

安装为可编辑包后可运行：

```bash
lark-doc-dl
```

## 递归导出说明

### 1. 从本地 Markdown 递归导出

适合本地 Markdown 文件中明确包含飞书链接的场景。程序会解析 Markdown 链接和裸 URL，并递归导出链接中的子文档。

### 2. 从飞书 URL 递归导出

适合飞书 Wiki 子页面目录场景。该方式不依赖导出的 Markdown 是否包含子页面链接，而是通过飞书 Wiki API 发现子节点：

1. 解析 `/wiki/`、`/docx/`、`/sheets/`、`/base/` 等 URL
2. 使用 `wiki.spaces.get_node` 解析 Wiki 节点信息
3. 使用 `wiki.nodes.list` 获取子页面
4. 递归导出当前页面与子页面

## 测试

```bash
set PYTHONPATH=src
python -m pytest tests -v
```

Git Bash / MSYS 环境：

```bash
PYTHONPATH=src python -m pytest tests -v
```

## 项目结构

```text
src/lark_doc_dl/
  config.py                    # lark-cli 路径和本地配置
  gui_main.py                  # GUI 入口
  gui/                         # PySide6 界面组件
  models/document.py           # 文档与导出任务模型
  services/auth_manager.py     # 飞书认证状态管理
  services/export_engine.py    # lark-cli drive +export 封装
  services/search_service.py   # 搜索、Wiki、云空间浏览封装
  services/recursive_exporter.py # 递归导出逻辑
tests/
  test_recursive_exporter.py
```

## 注意事项

- 本项目不保存飞书账号密钥；认证信息由 `lark-cli` 自身管理。
- 导出目录建议选择用户明确指定的位置，避免把导出产物提交进仓库。
- 如果 `lark-cli` 不在 PATH 中，可通过环境变量 `LARK_CLI` 指定可执行文件路径。
