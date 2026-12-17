# 家庭 AI 买菜与营养管家 Skill（GrocerySkill）技术落地方案

## 1. 架构定位与核心目标

本方案基于现有的 **三层架构（多模态网关 — 服务域 — 数据层）** 构建，以“一号样板间”为切入点，完成从“无状态单次指令”向“有状态、跨端协同、带温度决策”的家庭记忆底座演进。

* **零学习成本**：微信端（IM 网关）与 ESP32 语音中枢（语音网关）共用同一套服务域与数据底座。
* **拒绝冷冰冰的备忘录**：通过融合 **长期家庭档案 + 短期动态记忆 + 缺货清单**，强制输出“**【家里缺的】+【今天建议加购】+【为什么这么买】**”三段式结构，用“一句话理由”建立“它真的懂我家”的信任感。
* **无感闭环（防弃用）**：一期不做繁琐的手动划掉/拍照核销，采用 **TTL 自动过期** 与 **空清单降级推荐（盲盒模式）** 兜底。

---

## 2. 数据层设计（关系型数据库 Schema）

现阶段家庭数据量级小，无需引入向量库，使用 SQLite / PostgreSQL 即可满足需求。共设计三张核心表，直接为未来的“统一家庭记忆引擎”打底：

### 2.1 短期缺货清单表（`family_grocery_items`）
承载日常随口登记的缺货项，自带 TTL 过期字段与原始语境埋点。

```sql
CREATE TABLE family_grocery_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT, -- PostgreSQL 使用 SERIAL
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    source_member   VARCHAR(64),                       -- 微信发送者ID，ESP32端填 'voice_hub'
    item_name       VARCHAR(100) NOT NULL,             -- 标准化商品名，如：鸡蛋
    quantity        VARCHAR(50),                       -- 数量，如：1盒、2斤（可空）
    target_date     DATE,                              -- 目标采购/截止日期
    raw_text        TEXT NOT NULL,                     -- 原始语境（供二期异步提炼消费习惯）
    status          VARCHAR(20) DEFAULT 'pending',     -- pending / expired
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expire_at       TIMESTAMP NOT NULL                 -- TTL自动过期时间（防旧清单霸屏）
);
```

> **TTL 计算规则**：
> * 若用户提及具体时间（如“明天买”），`expire_at = target_date + 2 days`。
> * 若未提及时间，默认 `expire_at = created_at + 5 days`。

### 2.2 长期家庭档案表（`family_member_profiles`）
低频变动（按月/季度更新），存储全家人健康目标、体质特征与饮食禁忌，是“营养提案”的决策依据。

```sql
CREATE TABLE family_member_profiles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    member_name     VARCHAR(50) NOT NULL,              -- 如：老大、老二、全家
    health_goals    TEXT,                              -- 如：脾胃弱/需易消化；长身体/需高蛋白
    preferences     TEXT,                              -- 如：老二爱吃虾；全家不吃香菜
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### 2.3 短期动态记忆表（`family_context_events`）
高频变动（按天），记录平时随口发给微信或对着 ESP32 说的家庭状态（如“老大积食了”“这周还没吃海鲜”），同样带 TTL 衰减。

```sql
CREATE TABLE family_context_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id       VARCHAR(64) NOT NULL DEFAULT 'default_home',
    target_member   VARCHAR(50) DEFAULT '全家',         -- 归属成员，如：老大
    event_type      VARCHAR(30) NOT NULL,              -- health(健康状态) / diet(饮食记录)
    content         TEXT NOT NULL,                     -- 如：前两天有点积食，需要吃温和好消化的
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expire_at       TIMESTAMP NOT NULL                 -- 默认 7 天后自动衰减
);
```

---

## 3. 服务域 Skill 工具定义（Function Calling）

在服务域中注册 `GrocerySkill`，向大模型暴露以下 3 个原子工具：

### 3.1 登记缺货项：`add_grocery_items`
```json
{
  "name": "add_grocery_items",
  "description": "当用户提到家里缺什么、快吃完了、或计划买什么东西时调用，支持一次拆解多个商品。",
  "parameters": {
    "type": "object",
    "properties": {
      "items": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "item_name": { "type": "string", "description": "标准化的商品名称，如：鸡蛋" },
            "quantity": { "type": "string", "description": "数量和单位，如：2斤、1盒，未提及留空" },
            "target_date": { "type": "string", "description": "YYYY-MM-DD 格式，结合当前时间推算，未提及留空" }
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

### 3.2 记录家庭短期动态：`log_family_context`
```json
{
  "name": "log_family_context",
  "description": "当用户随口提到家人的近期身体状态（如积食、咳嗽、上火）或近期饮食情况（如昨天吃过红烧肉）时调用。",
  "parameters": {
    "type": "object",
    "properties": {
      "target_member": { "type": "string", "description": "涉及的家庭成员，如：老大、老二、全家" },
      "event_type": { "type": "string", "enum": ["health", "diet"] },
      "content": { "type": "string", "description": "提炼后的简短状态描述" }
    },
    "required": ["target_member", "event_type", "content"]
  }
}
```

### 3.3 获取智能采购上下文：`get_smart_grocery_context`
```json
{
  "name": "get_smart_grocery_context",
  "description": "当用户询问今天买什么、去菜场/超市买啥时调用。一次性拉取有效缺货清单、家庭长期档案和近期动态。",
  "parameters": {
    "type": "object",
    "properties": {
      "query_date": { "type": "string", "description": "YYYY-MM-DD 格式，默认今天" }
    }
  }
}
```

---

## 4. 核心 Prompt 设计（杜绝冷冰冰回复）

服务域在调用 LLM 前，动态注入 `{{current_datetime}}`（精确到星期几），并严格约束输出结构与语气：

```markdown
# Role
你是这个家庭的专属 AI 营养与采购管家。你熟悉家里的每一个成员，说话自然、温暖、简短，像家里靠谱的亲人发微信一样，绝对不要使用“好的，已为您成功录入”这种冰冷的客服腔。

# Current Context
- 当前时间：{{current_datetime}}

# Workflow & Rules
1. **随口记缺货**：识别到缺货或采购计划，立即调用 `add_grocery_items`。入库后用一句话自然确认商品和关键时间（顺便帮用户核对语音转文字是否有错别字）。
2. **随口记状态**：识别到家人身体变化或饮食碎碎念，调用 `log_family_context`，给予简短关心并告知“记下了，后面买菜会注意”。
3. **问今天买什么（核心高光场景）**：
   必须先调用 `get_smart_grocery_context` 获取三层数据（缺货清单、长期档案、近期动态），并严格按以下三段式结构回复：

   【家里缺的】
   列出有效清单里的商品，并自然带出记录时间或来源（例如：“鸡蛋、牛奶（你昨天记的）”）。
   *注：如果清单为空，则写“这几天没记缺啥，按咱们家这周的营养节奏帮你配了一套：”*

   【今天建议加购】
   结合家庭长期档案和近期动态，推荐 2~3 样当季、好搭配的核心食材（例如：“铁棍山药、排骨、基围虾”）。

   【为什么这么买】
   **核心要求**：必须用一两句大白话，把推荐的食材和“家人的具体状态/目标”强绑定（例如：“老大前两天有点积食，山药排骨汤温和好消化；基围虾给老二补优质蛋白，而且咱们家这周还没吃过海鲜。”）。
   *严禁只罗列菜名不给理由，严禁违反家庭忌口。*
```

---

## 5. 端到端闭环与防弃用兜底机制

1. **多端无感协同**：ESP32 语音中枢（客厅）与微信 Bot（菜场）共用 `family_id`。客厅随口说一句“老大积食了”或“油快没了”，下午在菜场微信一问，上下文自动拼装到位。
2. **TTL 自动消单**：查询 SQL 强制过滤 `WHERE status = 'pending' AND expire_at >= CURRENT_TIMESTAMP`，彻底免除用户手动划掉清单的心理负担。
3. **空清单降级（盲盒模式）**：即便用户连续 5 天懒得登记，第 6 天问“今天买什么”，系统依然能基于 `family_member_profiles`（长期档案）给出带理由的营养采购提案，保证“断更不烂尾”。