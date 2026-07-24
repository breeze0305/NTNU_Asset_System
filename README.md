# NTNU Asset Management System

NTNU Asset Management System 是面向 NTNU（國立臺灣師範大學）使用情境設計的通用資產管理系統，可用於實驗室、研究室或小型單位集中管理設備、電腦、儀器與其他財產資料。

系統以 Flask 撰寫，使用 JSON 檔案保存資料，不需要額外資料庫，適合校內少量使用者、內部網路或 Cloudflare Tunnel 等受控環境部署。

## 功能特色

* 登入後才能使用系統
* 以 NTNU 校內常見財產欄位與管理流程為核心
* 支援多組織隔離，每個組織的財產、照片、操作紀錄與備份彼此分離
* 全域 `admin` 建立組織，並可新增、重設密碼或刪除各組織 Manager
* 組織內三種角色權限：`manager`、`uploader`、`viewer`
* 財產清單、詳細資料、照片管理
* 即時關鍵字搜尋，不重新整理頁面
* 多條件篩選，支援 `AND` / `OR`
* 篩選欄位會依資料型態切換輸入元件，例如日期選擇器、數字輸入與下拉選單
* 數值篩選，例如金額大於指定數字
* 滑鼠移到清單列時可預覽財產照片並自動輪播
* 組織 Manager 可新增、編輯、刪除財產
* 組織 Manager 可批次刪除、建議報廢、報廢、恢復使用
* 支援單筆或多筆 JSON 新增財產
* 支援 JSON / ZIP 匯入與 ZIP 匯出
* 操作紀錄，包含登入、搜尋、查看、資料異動與權限拒絕
* 每個組織每 4 天自動建立本地 ZIP 備份，最多保留 8 份

## 角色權限

| 角色 | 權限 |
| --- | --- |
| `admin` | 全域管理員，可建立組織，並新增、重設密碼或刪除各組織 Manager；不直接存取任何組織的財產資料 |
| `manager` | 組織內管理員，可管理該組織的財產、照片、狀態、匯入匯出、操作紀錄及所有組織內使用者，也可建立、升級、降級或管理其他 Manager |
| `viewer` | 查看財產清單、詳細資料與照片，使用搜尋與篩選 |
| `uploader` | 擁有 viewer 權限，並可在財產詳細頁上傳照片 |

`uploader` 不能新增、編輯、刪除財產，不能修改狀態，也不能刪除照片。
全域 `admin` 與組織 `manager` 都能管理組織 Manager：前者跨組織管理 Manager 帳號，後者透過該組織的使用者管理功能調整角色與帳號。系統不允許刪除目前登入的帳號，也不允許刪除或降級組織內最後一位 Manager。
組織之間完全隔離；組織內使用者只能看到自己組織的財產、照片、匯入匯出資料與操作紀錄。

## 快速開始

### 1. 安裝

```bash
git clone <your-repository-url>
cd lab_management_sys
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

如果你使用 Conda，也可以：

```bash
conda create -n flask python=3.11
conda activate flask
pip install -r requirements.txt
```

### 2. 啟動

```bash
python app.py
```

或：

```bash
conda run -n flask python app.py
```

預設監聽：

```text
0.0.0.0:5007
```

瀏覽器開啟：

```text
http://localhost:5007
```

### 3. 預設帳號

第一次啟動時，如果 `data/users.json` 不存在，系統會自動建立：

```text
aiot-lab 組織 Manager
帳號：admin
密碼：admin

全域 Admin
帳號：system-admin
密碼：admin
```

若既有系統已經有 `admin` 帳號，會被遷移為 `aiot-lab` 的 `manager`；全域 Admin 會使用 `system-admin/admin`。正式使用前請立刻修改預設密碼，並由全域 Admin 建立需要的組織與第一個 Manager。

同一帳號在 15 分鐘內登入失敗 5 次會鎖定 15 分鐘；登入後導向只接受本站內的絕對路徑。新密碼不可與目前密碼相同；密碼更新後該帳號所有既有 Session 會失效，更新自己時會立即回到登入頁。

## 資料儲存

系統會在 `data/` 目錄保存執行期資料：

```text
data/
  organizations.json           組織清單
  users.json                   全域使用者清單
  global_activity_logs.json    全域 Admin 操作紀錄
  organizations/
    aiot-lab/
      assets.json              該組織財產資料
      activity_logs.json       該組織操作紀錄
      backup_state.json        該組織自動備份狀態
      backups/                 該組織本地自動備份 ZIP
      photos/                  該組織財產照片
```

這些檔案預設不會被 Git 追蹤。舊版單一組織資料會在啟動時歸入 `aiot-lab`。

## 財產欄位

目前系統保留實驗室日常管理會用到的核心欄位：

* 取得日期
* 財產編號
* 財產分號
* 財產名稱
* 財產別名
* 型式
* 廠牌
* 數量
* 金額
* 使用年限
* 保管單位
* 保管人
* 使用單位
* 使用人
* 存置地點
* 備註

系統另外維護下列欄位：

* `index`：畫面顯示為「序號」
* `id`
* `建立日期`
* `上傳者`
* `修改日期`
* `修改者`
* `狀態`
* `photos`

`財產編號` 與 `財產分號` 的組合是組織內唯一鍵；一般新增、JSON 新增與編輯都不允許產生重複組合，欄位前置零會保留。

財產狀態只能在建立後手動修改，JSON 新增或新增表單不接受狀態欄位。狀態選項包含：

* `使用中`
* `建議報廢`
* `報廢`

## JSON 新增格式

組織 Manager 可以在新增財產頁上傳 JSON。JSON 新增支援單筆物件或多筆陣列，不支援圖片；圖片需在財產建立後手動上傳。

單筆範例：

```json
{
  "取得日期": "113.03.15",
  "財產編號": "3140101-003",
  "財產分號": "0046381",
  "財產名稱": "個人電腦",
  "財產別名": "個人電腦(無螢幕)",
  "型式": "S500TE",
  "廠牌": "ASUS",
  "數量": "1",
  "金額": "37000",
  "使用年限": "4",
  "保管單位": "跨域科技產業創新研究學院",
  "保管人": "陳怡韵",
  "使用單位": "電機工程學系",
  "使用人": "林政宏",
  "存置地點": "機電大樓TB511",
  "備註": "可填寫任意補充內容"
}
```

多筆範例：

```json
[
  {
    "財產編號": "3140101-003",
    "財產名稱": "個人電腦",
    "存置地點": "機電大樓TB511"
  },
  {
    "財產編號": "3140101-004",
    "財產名稱": "示範財產",
    "備註": "缺少或留空的欄位會套用系統預設值"
  }
]
```

缺少或空白欄位會套用預設值：

| 欄位 | 預設值 |
| --- | --- |
| 取得日期 | 當天日期，民國年格式，例如 `115.07.02` |
| 財產編號、財產分號、財產名稱、財產別名、型式、廠牌 | 空白 |
| 數量 | `1` |
| 金額 | `0` |
| 使用年限 | `0` |
| 保管單位、保管人、使用單位 | `無` |
| 使用人 | `林政宏` |
| 存置地點 | `aiot-lab` |
| 備註 | `無` |

不存在於規格中的 key 會被忽略。

## 匯入與匯出

組織 Manager 可從主頁匯入資料：

* `.json`：單筆或多筆財產資料
* `.zip`：包含 `assets.json` 與 `photos/` 的資料包

匯入會依 `財產編號`＋`財產分號` 合併：同一組合更新既有財產並保留內部 ID，不同組合才新增；合法狀態與建立資訊會從匯入資料恢復。同一匯入檔若包含重複組合，會整批拒絕，不做部分寫入。重複匯入同一份匯出檔不會增加財產筆數。

組織 Manager 也可匯出 ZIP。匯出內容只包含目前組織資料：

* `assets.json`
* `photos/`

## 操作紀錄

組織 Manager 可在使用者管理頁查看該組織最近 200 筆操作紀錄。各組織最多保留最近 5000 筆紀錄。

紀錄事件包含：

* 登入成功、登入失敗、登出
* 未登入或權限不足的拒絕紀錄
* 瀏覽財產清單、即時搜尋、多條件篩選
* 查看財產詳細資料
* 新增、編輯、刪除財產
* 單筆或批次修改狀態
* 上傳或刪除照片
* 匯入、匯出資料
* 新增、更新、刪除組織內使用者

## 自動備份

系統啟動後會在背景檢查備份狀態。預設規則：

* 每個組織每 4 天建立一次 ZIP 備份
* 備份位置：`data/organizations/<organization-slug>/backups/`
* 檔名格式：`lab-assets-backup-YYYYMMDD-HHMMSS.zip`
* 最多保留 8 份
* 超過時自動刪除最舊的備份
* 同一台主機只會由一個程序啟動背景備份 worker
* 每份 ZIP 只包含該組織的 `assets.json`
* 不包含使用者、密碼雜湊、照片、操作紀錄、備份狀態或其他組織資料

## 測試

```bash
python -m unittest discover -s tests
```

或：

```bash
conda run -n flask python -m unittest discover -s tests
```

目前測試涵蓋：

* 登入與角色權限
* 組織管理與跨組織資料隔離
* 財產清單與詳細頁
* 即時搜尋與 AND / OR 篩選
* JSON 新增與匯入匯出
* 財產狀態與批次操作
* 照片上傳、刪除與路徑穿越防護
* 操作紀錄
* 本地自動備份

## 部署提醒

這個專案使用 Flask 內建開發伺服器，適合內部小工具或受控環境。若要對外提供服務，建議放在 Cloudflare Tunnel、反向代理或 WSGI server 後方。

請務必：

* 修改預設 `admin/admin` 與 `system-admin/admin` 密碼
* 不要提交 `data/` 裡的正式資料
* 定期下載或同步各組織 `data/organizations/<organization-slug>/backups/`
* 若暴露到公網，請補上 HTTPS、反向代理與額外存取控制

## 專案結構

```text
app.py                 Flask 主程式
requirements.txt       Python 套件需求
static/style.css       介面樣式
templates/             Jinja2 HTML 模板
tests/test_app.py      unittest 測試
data/                  執行期資料，不納入版本控制
```

## License

This project is proprietary software.

Copyright (c) 2026.

All rights reserved. Unauthorized copying, modification, redistribution, or commercial use is prohibited without prior written permission.
