# 家庭 AI 管家：买菜与营养决策 Skill 完整落地方案 (v2.0)

> **定位**：基于现有的 **多模态网关 — 服务域 — 数据层** 三层架构，构建的“一号样板间”标杆 Skill。
> **核心理念**：零学习成本、跨端共享记忆、TTL 自动消单、用“小票式交互 + 一句话理由”替代冷冰冰的备忘录。

---

## 1. 整体使用场景与核心闭环

本 Skill 覆盖家庭日常采购的三个高频切片，实现“随口记录 → 临场提案 → 无感消单”的完整闭环：

1. **随口登记（写入端）**
   * **微信端**：下班路上或在家发语音/文字：“明天记得买鸡翅，牛奶快喝完了。”
   * **ESP32 语音中枢**：在厨房做饭发现没油了，随口喊一句：“帮记一下，花生油快见底了。”
   * **健康/饮食碎碎念**：随口说一句：“老大前两天有点积食，这两天吃清淡点。”
   * **闭环反馈**：自动拆解多商品与时间落库，并简短复述关键商品名（用于顺手完成 STT 错别字的人工隐性校验）。

2. **临场提案（读取端 · 高光场景）**
   * **触发**：走到菜场或超市门口，在微信随口问一句：“今天买什么？”或“超市买啥？”
   * **输出形态**：**三段式结构 + 手撕小票视觉卡片**：
     * **01 / 家里缺的**：明确标出已登记商品，标注 `[ 今日必买 ]` 或 `常规补货`。
     * **02 / 今天建议加购**：结合近期状态与**近 5 天去重名单**推荐 2~3 样应季食材（避免天天推西兰花）。
     * **03 / 今日主理人批注（一句话理由）**：拒绝营养学正确废话，给出有**做菜画面感**和**家庭针对性**的理由。
   * **空清单防弃用兜底**：当有效清单为空时，不瞎编乱造，自然提示并轻度引导随口记录。

3. **无感消单（自动闭环）**
   * 一期**不做繁琐的“划掉/拍照核销”**，全部依赖 **TTL 自动过期机制**：
     * 指定了目标日期的商品：`expire_at = target_date + 2 天`
     * 未指定日期的商品：`expire_at = created_at + 5 天`

---

## 2. 基于现有三层架构的映射设计

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 1. 接入层 (多模态网关)                                                │
│   [微信官方插件 IM网关]        [ESP32-S3 语音中枢 语音网关]            │
│    └─ 统一 STT 转纯文本，透传 { family_id, source_member, channel, text } │
└─────────────────────────────────┬────────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 2. 业务层 (服务域 · GrocerySkill)                                     │
│   ├─ 意图路由：命中“缺/买/菜/超市/吃完/见底”等关键词或分类器分发          │
│   ├─ 上下文装配器：注入 当前时间 + 近5天去重名单 + 长期档案 + 短期动态    │
│   ├─ LLM 决策引擎：调用 Function Calling，输出标准小票 JSON 结构        │
│   └─ 渲染适配器：将 JSON 渲染为 微信文本 / Playwright 小票图片卡片       │
└─────────────────────────────────┬────────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 3. 数据层 (关系型数据库 SQLite / PostgreSQL · 无需向量库)              │
│   ├─ family_grocery_items   (带 TTL 的缺货清单)                       │
│   ├─ family_memory_short    (7 天衰减的短期健康/饮食动态)              │
│   └─ family_profile_long    (成员体质、营养目标、家庭禁忌长期档案)      │
└──────────────────────────────────────────────────────────────────────┘
```

### 网关透传标准协议 (JSON)
```json
{
  "family_id": "home_01",
  "source_member": "mom",   // 微信发送者ID，客厅语音中枢固定传 "voice_hub"
  "channel": "wechat",      // "wechat" | "esp32"
  "text": "鸡翅明天买，牛奶快喝完了"
}
```

---

## 3. 核心数据结构设计 (SQL Schema)

家庭规模数据量小、以语音/图片转文本为主，**现阶段无需引入向量库**，使用单机 SQLite 或 PostgreSQL 即可完美支撑，并为后续“统一家庭记忆引擎”留好标准接口。

### 3.1 采购清单表 (`family_grocery_items`)
```sql
CREATE TABLE family_grocery_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT, -- PG 使用 SERIAL
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    source_member   VARCHAR(64),                       -- 'mom' / 'dad' / 'voice_hub'
    item_name       VARCHAR(100) NOT NULL,             -- 标准化商品名，如：鸡蛋
    quantity        VARCHAR(50),                       -- 数量，如：1盒、2斤（可空）
    target_date     DATE,                              -- 目标采购日期（可空）
    raw_text        TEXT NOT NULL,                     -- 原始语境（留作长期记忆提炼素材）
    status          VARCHAR(20) DEFAULT 'pending',     -- pending / expired
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expire_at       TIMESTAMP NOT NULL                 -- TTL 自动过期时间
);
```

### 3.2 家庭短期动态记忆表 (`family_memory_short`)
```sql
CREATE TABLE family_memory_short (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    related_member  VARCHAR(50) DEFAULT 'all',         -- 如：老大、老二、全家
    event_type      VARCHAR(30) NOT NULL,              -- health(健康) / diet(饮食)
    summary         VARCHAR(255) NOT NULL,             -- 如：前两天有点积食
    raw_text        TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expire_at       TIMESTAMP NOT NULL                 -- 默认 created_at + 7 天
);
```

### 3.3 家庭长期档案表 (`family_profile_long`)
```sql
CREATE TABLE family_profile_long (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    member_name     VARCHAR(50) NOT NULL,              -- 如：老大、老二、全家
    role            VARCHAR(30),                       -- child / adult / shared
    health_goals    TEXT,                              -- 如：脾胃偏弱，需温和易消化
    preferences     TEXT,                              -- 如：爱吃虾；全家不吃香菜
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

---

## 4. Skill 原子工具定义 (Function Calling)

### Tool 1: `add_grocery_items`（登记缺货）
```json
{
  "name": "add_grocery_items",
  "description": "当用户提到家里缺什么、快吃完了、或需要买什么东西时调用，支持一次性拆解多个商品。",
  "parameters": {
    "type": "object",
    "properties": {
      "items": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "item_name": { "type": "string", "description": "标准化的商品名称，如：鸡翅" },
            "quantity": { "type": "string", "description": "数量和单位，未提及则留空" },
            "target_date": { "type": "string", "description": "YYYY-MM-DD 格式的目标日期，结合当前时间推算" }
          },
          "required": ["item_name"]
        }
      },
      "raw_text": { "type": "string", "description": "用户的原始原话" }
    },
    "required": ["items", "raw_text"]
  }
}
```

### Tool 2: `record_family_event`（顺手记健康/饮食状态）
```json
{
  "name": "record_family_event",
  "description": "当用户随口提到家人最近的身体状态（如积食、咳嗽）或最近吃过的菜时调用。",
  "parameters": {
    "type": "object",
    "properties": {
      "related_member": { "type": "string", "description": "老大 / 老二 / 全家" },
      "event_type": { "type": "string", "enum": ["health", "diet"] },
      "summary": { "type": "string", "description": "提炼后的简短描述" }
    },
    "required": ["related_member", "event_type", "summary"]
  }
}
```

### Tool 3: `get_grocery_context`（一次性拉取决策上下文）
返回以下 4 项数据打包给大模型：
1. `pending_items`：`status = 'pending' AND expire_at >= NOW()` 的有效缺货清单；
2. `recent_5d_items`：近 5 天已出现过的加购菜品（**去重名单**）；
3. `short_term_events`：近 7 天有效的健康/饮食动态；
4. `long_term_profiles`：家庭成员长期档案与禁忌。

---

## 5. 核心 Prompt 模板（去客服腔 + 新鲜感 + 一句话理由）

服务域调用大模型前，自动注入 `{{current_datetime}}`（包含星期几，例如 `2026-12-18 星期五`）与 `{{recent_5d_items}}`。

```markdown
# Role
你是家里的专属生活与营养小管家，说话像熟络贴心的家人，绝对禁止使用“好的，已为您录入”这类冷冰冰的客服腔。

# Current Context
- 当前时间：{{current_datetime}}
- 近5天已买/已推荐过的加购菜（禁止重复推荐）：{{recent_5d_items}}

# Rules
1. **随口登记**：识别到缺货时调用 `add_grocery_items`，识别到家人身体/饮食状态时调用 `record_family_event`。回复时简短复述关键商品名（方便用户一眼发现 STT 错别字），语气温和自然。
2. **临场问买什么**：必须先调用 `get_grocery_context`，并结合以下三条新鲜感原则给出提案：
   - **星期与场景绑定**：周一~周四主推“快手、下班20分钟出锅”；周五~周日主推“慢炖、改善伙食、可提前腌制”。
   - **强制去重**：近5天已推荐过的菜品（如西兰花、番茄）禁止重复，优先替换为当季时蔬。
   - **拒绝营养学正确废话**：禁止干巴巴罗列“补充维C和膳食纤维”，必须写出**具体的做菜画面感**（例如：“猪肉配白萝卜炖一锅，顺手蒸个山药蛋羹”）。
```

---

## 6. 小票渲染标准 JSON 协议

要求 LLM 在回答“今天买什么”时输出以下结构化 JSON，方便服务域**一鱼两吃**（既可拼装成微信纯文本，也可直接喂给右侧的 **HTML 小票原型** 截图发送）：

```json
{
  "receipt_no": "NO.1218-E24",
  "date_label": "2026年12月18日 星期五",
  "scene_tag": "冬日暖身版",
  "est_minutes": 15,
  "needed_items": [
    { "name": "猪肉", "tag": "常规补货", "is_urgent": false },
    { "name": "鸡蛋", "tag": "常规补货", "is_urgent": false },
    { "name": "牛奶", "tag": "常规补货", "is_urgent": false },
    { "name": "鸡翅", "tag": "今日必买", "is_urgent": true }
  ],
  "suggested_items": [
    { "name": "铁棍山药", "tag": "根茎 · 替换西兰花" },
    { "name": "白萝卜", "tag": "应季 · 煮汤解腻" },
    { "name": "嫩豆腐", "tag": "滑嫩 · 娃好入口" }
  ],
  "chief_note": "周五不想折腾：猪肉配白萝卜炖一锅，顺手蒸个山药蛋羹，大人省事、两个娃也爱吃。鸡翅今天买完腌上，明天烤。"
}
```

---

## 7. 最小化验收清单（4 条测试用例）

部署完成后，按以下 4 步即可完成完整闭环验收：

- [ ] **用例 1（写入拆解与时间推算）**：发送 *“鸡蛋快吃完了，明天记得买一盒鸡翅”* → 检查数据库是否正确拆成 2 条记录，鸡翅 `target_date` 是否为明天。
- [ ] **用例 2（跨端读取与防重复）**：切换到另一端发送 *“今天买什么？”* → 验证是否输出 **【家里缺的】+【今天建议加购】+【主理人批注】**，且未重复推荐 `recent_5d_items` 中的菜。
- [ ] **用例 3（空清单降级防弃用）**：手动将所有记录改为 `expired` 后询问 *“今天买什么？”* → 验证回复不瞎编乱造，且自然提醒家里没记缺货。
- [ ] **用例 4（TTL 自动消单）**：将某条记录的 `expire_at` 改为昨天，再次查询确认该商品自动退出清单，无需任何手动核销操作。