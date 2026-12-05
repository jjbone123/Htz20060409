# -*- coding: utf-8 -*-
"""
岗位推荐引擎（学生 → 岗位）
============================================================
输入一名学生的在校真实数据（五维得分、专业、技能、奖项、科研），
输出其对每个岗位的适配分排序、可解释推荐理由、能力短板诊断与提升建议。

采用「双引擎融合」，全部基于 Python 标准库实现，离线可运行、零外部依赖：
  1. 规则引擎（RuleEngine）：可解释加权评分
        规则适配分 = 0.80×五维加权分 + 0.12×专业匹配 + 0.08×技能匹配
        与系统「AI 智能匹配」模块的 fit_score 口径保持一致。
  2. 随机森林引擎（RFEngine）：CART 回归树 + Bagging + 特征随机子空间
        以规则引擎为“教师模型”，在合成学生样本上标注（知识蒸馏 / 弱监督），
        训练随机森林直接回归学生对各岗位的适配分，捕捉维度间的非线性关系。
  最终适配分 = 0.70×规则适配分 + 0.30×随机森林预测分。

设计要点：规则引擎保证可解释与冷启动，随机森林提供机器学习建模能力，
二者融合兼顾“可解释、可落地、轻量化”。
"""
import os
import json
import math
import time
import random
from collections import Counter

# ------------------------------------------------------------
# 基础常量（与 server.py 保持同口径，独立定义以解除模块耦合）
# ------------------------------------------------------------
DIMS = ["academic", "honor", "practice", "sci", "quality"]
DIM_NAMES = {
    "academic": "学业",
    "honor": "荣誉",
    "practice": "实践",
    "sci": "科创",
    "quality": "综合素质",
}

# 相关专业分组：用于“相关专业”匹配与随机森林专业组特征
MAJOR_GROUPS = {
    "计算机类": ["计算机科学与技术", "软件工程", "人工智能", "数据科学与大数据技术",
                "物联网工程", "网络工程", "信息安全", "智能科学与技术"],
    "电子信息类": ["电子信息工程", "通信工程", "电子科学与技术", "微电子科学与工程",
                  "集成电路设计与集成系统"],
    "机械自动化类": ["机械设计制造及其自动化", "自动化", "电气工程及其自动化",
                    "机器人工程", "智能制造工程"],
    "经管类": ["工商管理", "市场营销", "人力资源管理", "会计学",
              "国际经济与贸易", "电子商务"],
    "艺术设计类": ["视觉传达设计", "环境设计", "数字媒体艺术", "产品设计"],
}
GROUP_ORDER = ["计算机类", "电子信息类", "机械自动化类", "经管类", "艺术设计类"]


def major_group_of(major):
    """返回专业所属分组，未收录返回“其他”。"""
    for g, ms in MAJOR_GROUPS.items():
        if major in ms:
            return g
    return "其他"


# 技能归一化别名表：键为规范名，值为可接受的写法（均已小写、去空格）
SKILL_ALIASES = {
    "c语言": ["c语言", "c"],
    "c++": ["c++", "cpp"],
    "c#": ["c#", "csharp"],
    "python": ["python", "py"],
    "java": ["java"],
    "sql": ["sql", "mysql"],
    "数据库": ["数据库", "database"],
    "linux": ["linux"],
    "机器学习": ["机器学习", "ml"],
    "深度学习": ["深度学习", "dl"],
    "数据分析": ["数据分析", "数据挖掘"],
    "嵌入式": ["嵌入式", "单片机", "stm32", "51单片机"],
    "电路设计": ["电路设计", "硬件电路", "pcb"],
    "photoshop": ["photoshop", "ps"],
    "illustrator": ["illustrator", "ai"],
    "ui设计": ["ui设计", "ui"],
    "运营": ["运营", "新媒体运营", "用户运营"],
    "文案策划": ["文案策划", "文案", "策划"],
    "web开发": ["web开发", "web", "网站开发"],
}

# 短板维度的通用提升建议（与 server.py student_detail 同口径）
DIM_ADVICE = {
    "academic": "制定学期学习计划，重点攻克专业核心课程，可参加学业帮扶与专业竞赛集训。",
    "honor": "积极参与评优评奖与文体活动，积累荣誉证明，提升综合素质竞争力。",
    "practice": "多参加实习、实训与企业项目，把理论转化为可展示的实践成果。",
    "sci": "主动申请大学生创新创业训练计划项目，尽早接触科研与学科竞赛。",
    "quality": "参与团队协作、学生组织与社会服务，锻炼沟通与组织协调能力。",
}

# 适配分等级阈值
LEVEL_RULES = [
    (80.0, "强烈推荐"),
    (70.0, "推荐"),
    (60.0, "可考虑"),
    (0.0, "谨慎选择"),
]


def level_of(score):
    for low, label in LEVEL_RULES:
        if score >= low:
            return label
    return "谨慎选择"


# ============================================================
# 一、特征工程
# ============================================================
def normalize_skill(name):
    """技能名归一化：小写、去空格、统一符号，并映射到规范名。"""
    if not name:
        return ""
    s = str(name).strip().lower().replace(" ", "").replace("　", "")
    for canon, aliases in SKILL_ALIASES.items():
        if s in aliases:
            return canon
    return s


def award_level(awards):
    """奖项最高级别：国家级=3，省级=2，校级/其他=1，无=0。"""
    if not awards:
        return 0
    lv = 0
    for a in awards:
        s = str(a)
        if ("国家" in s) or ("全国" in s) or ("国赛" in s):
            lv = max(lv, 3)
        elif "省" in s:
            lv = max(lv, 2)
        else:
            lv = max(lv, 1)
    return lv


# 随机森林数值特征定义（顺序固定）
# 5 个五维分 + 6 个专业组 one-hot + 4 个经历强度特征 = 15 个
RF_FEATURE_NAMES = (
    [DIM_NAMES[d] for d in DIMS]
    + GROUP_ORDER + ["其他专业"]
    + ["技能数量", "奖项数量", "奖项最高级别", "科研数量"]
)


def student_features(student):
    """把学生映射为固定长度的数值特征向量（15 维）。"""
    scores = student.get("scores", {}) or {}
    group = major_group_of(student.get("major", ""))
    n_skills = len(student.get("skills", []) or [])
    awards = student.get("awards", []) or []
    n_sci = len(student.get("sci_exp", []) or [])

    vec = [float(scores.get(d, 0) or 0) for d in DIMS]
    vec += [1.0 if group == g else 0.0 for g in GROUP_ORDER]
    vec.append(1.0 if group == "其他" else 0.0)
    vec.append(min(n_skills, 10) / 10.0)
    vec.append(min(len(awards), 5) / 5.0)
    vec.append(award_level(awards) / 3.0)
    vec.append(min(n_sci, 3) / 3.0)
    return vec


# ============================================================
# 二、规则引擎（可解释加权评分）
# ============================================================
class RuleEngine:
    def major_match(self, major, major_req):
        """专业匹配度：精确100 / 同专业组70 / 不相关30 / 无要求60。"""
        if not major_req:
            return 60.0
        if major in major_req:
            return 100.0
        g = major_group_of(major)
        if g != "其他" and any(major_group_of(m) == g for m in major_req):
            return 70.0
        return 30.0

    def skill_match(self, skills, skill_req):
        """技能匹配度（归一化 + 别名 + 双向子串包含），返回(分数, 命中要求列表)。"""
        if not skill_req:
            return 50.0, []
        have = [normalize_skill(s) for s in (skills or [])]
        have_set = set(have)
        hit_req = []
        for req in skill_req:
            r = normalize_skill(req)
            matched = r in have_set
            # 长度≥2 的技能允许双向子串包含，避免单字符（如 C）误命中
            if not matched and len(r) >= 2:
                matched = any(r in h or h in r for h in have if len(h) >= 2)
            if matched:
                hit_req.append(req)
        score = round(len(hit_req) / len(skill_req) * 100.0, 1)
        return score, hit_req

    def weighted_score(self, student, weights):
        """按岗位权重计算五维加权分（0-100）。"""
        total_w = sum((weights or {}).get(d, 0) for d in DIMS)
        if total_w <= 0:
            return 0.0
        scores = student.get("scores", {}) or {}
        v = sum((scores.get(d, 0) or 0) * (weights or {}).get(d, 0) for d in DIMS) / total_w
        return round(v, 1)

    def evaluate(self, student, job):
        """返回单个岗位的规则评估明细。"""
        weights = job.get("weights", {}) or {}
        weighted = self.weighted_score(student, weights)
        major = self.major_match(student.get("major", ""), job.get("major_req", []))
        skill, hit_req = self.skill_match(student.get("skills", []), job.get("skill_req", []))
        rule_score = round(0.80 * weighted + 0.12 * major + 0.08 * skill, 1)
        missing = [r for r in job.get("skill_req", []) if r not in hit_req]
        return {
            "weighted": weighted,
            "major_match": round(major, 1),
            "skill_match": skill,
            "rule_score": rule_score,
            "matched_skills": hit_req,
            "missing_skills": missing,
        }


# ============================================================
# 三、随机森林引擎（CART 回归树，纯标准库）
# ============================================================
class _RegressionTree:
    """多输出 CART 回归树：叶节点保存各输出（岗位适配分）的均值。"""

    def __init__(self, n_features_try, max_depth, min_samples_split, rng):
        self.n_features_try = n_features_try
        self.max_depth = max_depth
        self.min_samples_split = min_samples_split
        self.rng = rng
        self.root = None
        self.importance = None  # 各特征累计加权 MSE 下降

    # ---- 节点工具 ----
    @staticmethod
    def _leaf_value(y):
        k = len(y[0])
        n = len(y)
        return [sum(row[j] for row in y) / n for j in range(k)]

    @staticmethod
    def _mse(y):
        """各输出方差之和（分裂准则，越小越纯）。"""
        n = len(y)
        if n == 0:
            return 0.0
        k = len(y[0])
        total = 0.0
        for j in range(k):
            mean = sum(row[j] for row in y) / n
            total += sum((row[j] - mean) ** 2 for row in y) / n
        return total

    def _candidate_thresholds(self, x, fi):
        vals = sorted(row[fi] for row in x)
        n = len(vals)
        cuts = set()
        for q in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9):
            cuts.add(vals[min(n - 1, int(n * q))])
        return sorted(cuts)

    def _best_split(self, x, y, idx, feat_pool):
        parent_mse = self._mse([y[i] for i in idx])
        n_parent = len(idx)
        best = None
        for fi in feat_pool:
            for thr in self._candidate_thresholds([x[i] for i in idx], fi):
                left, right = [], []
                for i in idx:
                    if x[i][fi] <= thr:
                        left.append(i)
                    else:
                        right.append(i)
                if not left or not right:
                    continue
                gain = (n_parent * parent_mse
                        - len(left) * self._mse([y[i] for i in left])
                        - len(right) * self._mse([y[i] for i in right]))
                if gain > 0 and (best is None or gain > best[0]):
                    best = (gain, fi, thr, left, right)
        return best

    def fit(self, x, y):
        n_features = len(x[0])
        self.importance = [0.0] * n_features
        self.root = self._build(x, y, list(range(len(x))), 0)

    def _build(self, x, y, idx, depth):
        if (depth >= self.max_depth
                or len(idx) < self.min_samples_split
                or self._mse([y[i] for i in idx]) < 1e-6):
            return {"leaf": True, "value": self._leaf_value([y[i] for i in idx])}

        feat_pool = self.rng.sample(range(len(x[0])),
                                    min(self.n_features_try, len(x[0])))
        split = self._best_split(x, y, idx, feat_pool)
        if split is None:
            return {"leaf": True, "value": self._leaf_value([y[i] for i in idx])}

        gain, fi, thr, left, right = split
        self.importance[fi] += gain
        return {
            "leaf": False, "fi": fi, "thr": thr,
            "left": self._build(x, y, left, depth + 1),
            "right": self._build(x, y, right, depth + 1),
        }

    def predict_one(self, vec):
        node = self.root
        while not node["leaf"]:
            node = node["left"] if vec[node["fi"]] <= node["thr"] else node["right"]
        return node["value"]

    # ---- 序列化（模型缓存） ----
    def to_dict(self):
        return {"root": self.root, "importance": self.importance}

    @classmethod
    def from_dict(cls, data, rng):
        t = cls(0, 0, 0, rng)
        t.root = data["root"]
        t.importance = data["importance"]
        return t


class RandomForestEngine:
    """随机森林回归：Bootstrap 抽样 + 特征随机子空间，多棵 CART 回归树投票平均。"""

    def __init__(self, n_trees=10, max_depth=8, min_samples_split=10,
                 n_features_try=5, sample_size=1800, seed=42):
        self.n_trees = n_trees
        self.max_depth = max_depth
        self.min_samples_split = min_samples_split
        self.n_features_try = n_features_try
        self.sample_size = sample_size
        self.seed = seed
        self.trees = []
        self.feature_importance = []

    # ---- 训练 ----
    def fit(self, x, y):
        rng = random.Random(self.seed)
        self.trees = []
        n = len(x)
        for t in range(self.n_trees):
            boot_idx = [rng.randrange(n) for _ in range(n)]
            bx = [x[i] for i in boot_idx]
            by = [y[i] for i in boot_idx]
            tree = _RegressionTree(self.n_features_try, self.max_depth,
                                   self.min_samples_split, rng)
            tree.fit(bx, by)
            self.trees.append(tree)
        self._compute_importance(x)

    def _compute_importance(self, x):
        n_features = len(x[0])
        acc = [0.0] * n_features
        for t in self.trees:
            for fi, g in enumerate(t.importance):
                acc[fi] += g
        total = sum(acc)
        self.feature_importance = (
            [round(v / total, 4) for v in acc] if total > 0 else [0.0] * n_features
        )

    # ---- 预测 ----
    def predict(self, vec):
        preds = [t.predict_one(vec) for t in self.trees]
        k = len(preds[0])
        return [sum(p[j] for p in preds) / len(preds) for j in range(k)]

    # ---- 序列化 ----
    def to_dict(self):
        return {
            "params": {
                "n_trees": self.n_trees, "max_depth": self.max_depth,
                "min_samples_split": self.min_samples_split,
                "n_features_try": self.n_features_try,
                "sample_size": self.sample_size, "seed": self.seed,
            },
            "trees": [t.to_dict() for t in self.trees],
            "feature_importance": self.feature_importance,
        }

    @classmethod
    def from_dict(cls, data):
        p = data["params"]
        rf = cls(**p)
        rf.trees = [_RegressionTree.from_dict(td, random.Random(0))
                    for td in data["trees"]]
        rf.feature_importance = data["feature_importance"]
        return rf


# ============================================================
# 四、合成样本生成（教师模型 = 规则引擎，弱监督 / 知识蒸馏）
# ============================================================
# 各专业组的候选技能池（用于合成贴近真实的学生技能）
GROUP_SKILL_POOL = {
    "计算机类": ["Python", "Java", "C++", "Linux", "数据库", "SQL", "Web开发",
                "数据结构与算法", "机器学习", "深度学习", "数据分析"],
    "电子信息类": ["C语言", "嵌入式", "电路设计", "PCB", "单片机", "Python",
                  "信号处理", "FPGA", "模电数电"],
    "机械自动化类": ["机械设计", "SolidWorks", "CAD", "3D打印", "Python",
                    "自动化控制", "PLC", "机器人"],
    "经管类": ["数据分析", "运营", "文案策划", "Excel", "SQL", "市场营销",
              "短视频运营", "电子商务", "Python"],
    "艺术设计类": ["Photoshop", "Illustrator", "UI设计", "AE动效", "平面设计",
                  "手绘", "三维建模"],
}

AWARD_POOL = [
    "全国大学生数学建模竞赛国家级一等奖",
    "“挑战杯”全国大学生课外学术科技作品竞赛国家级奖项",
    "中国国际大学生创新大赛省级金奖",
    "全国大学生英语竞赛C类二等奖",
    "蓝桥杯省赛二等奖",
    "省级优秀学生干部",
    "校级三好学生",
    "校级一等奖学金",
]


def _synthetic_students(jobs, n, rng):
    """以随机岗位为“能力倾向”，生成有相关性结构的合成学生。"""
    samples = []
    for _ in range(n):
        job = jobs[rng.randrange(len(jobs))]
        g = major_group_of(job["major_req"][0]) if job.get("major_req") else rng.choice(GROUP_ORDER)

        # 专业：70% 落在岗位要求专业内，30% 随机（引入噪声 / 跨专业情形）
        if job.get("major_req") and rng.random() < 0.7:
            major = rng.choice(job["major_req"])
        else:
            fallback = (job.get("major_req") or ["计算机科学与技术"])[0]
            group_majors = MAJOR_GROUPS.get(g, [fallback])
            major = rng.choice(group_majors)

        # 五维分：岗位高权重维度整体抬高，叠加随机噪声
        weights = job.get("weights", {})
        wmax = max(weights.get(d, 0) for d in DIMS) or 1
        scores = {}
        for d in DIMS:
            base = 45 + 25 * (weights.get(d, 0) / wmax)
            scores[d] = max(20, min(98, int(base + rng.uniform(-14, 14))))

        # 技能：每个岗位要求技能 60% 命中，再补若干同组技能
        skills = []
        for req in job.get("skill_req", []):
            if rng.random() < 0.6:
                skills.append(req)
        pool = GROUP_SKILL_POOL.get(major_group_of(major), ["Python"])
        for _ in range(rng.randint(1, 3)):
            skills.append(rng.choice(pool))
        skills = list(dict.fromkeys(skills))

        awards = rng.sample(AWARD_POOL, rng.randint(0, 2))
        sci_exp = [rng.choice([
            "主持大创项目：智能识别系统",
            "参与省级科研训练：传感监测",
        ])] if rng.random() < 0.4 else []

        samples.append({
            "major": major, "scores": scores, "skills": skills,
            "awards": awards, "sci_exp": sci_exp,
        })
    return samples


def build_forest(jobs, sample_size=1800, seed=42, cache_path=None):
    """用规则引擎标注合成样本并训练随机森林；支持磁盘缓存。"""
    # 岗位签名：岗位变化（数量/名称/权重）则缓存失效，自动重训
    signature = json.dumps(
        [(j["id"], j["name"], j.get("weights")) for j in jobs],
        ensure_ascii=False, sort_keys=True)

    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                blob = json.load(f)
            if blob.get("signature") == signature:
                return RandomForestEngine.from_dict(blob["model"])
        except Exception:
            pass

    rng = random.Random(seed)
    rule = RuleEngine()
    synth = _synthetic_students(jobs, sample_size, rng)

    x, y = [], []
    for st in synth:
        x.append(student_features(st))
        y.append([rule.evaluate(st, j)["rule_score"] for j in jobs])

    rf = RandomForestEngine(sample_size=sample_size, seed=seed)
    rf.fit(x, y)

    if cache_path:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"signature": signature, "model": rf.to_dict()},
                          f, ensure_ascii=False)
        except Exception as e:
            print("[Recommend] 模型缓存写入失败：%s" % e)
    return rf


# ============================================================
# 五、推荐主流程（融合 + 诊断 + 理由）
# ============================================================
def _dim_gaps(student, job, pass_line=60.0):
    """计算学生相对岗位的维度短板（岗位权重高但学生低于达标线的维度）。"""
    weights = job.get("weights", {})
    scores = student.get("scores", {}) or {}
    gaps = []
    for d in DIMS:
        sc = scores.get(d, 0) or 0
        if weights.get(d, 0) >= 20 and sc < pass_line:
            gaps.append({
                "dim": d, "dim_name": DIM_NAMES[d],
                "score": sc, "gap": round(pass_line - sc, 1),
            })
    return sorted(gaps, key=lambda x: x["gap"], reverse=True)


def _job_suggestions(rule_detail, gaps):
    """结合缺失技能与短板维度，生成针对该岗位的可执行提升建议。"""
    suggestions = []
    if rule_detail["missing_skills"]:
        suggestions.append(
            "补齐岗位关键技能：%s（可通过在线课程 + 课程项目积累作品）。"
            % "、".join(rule_detail["missing_skills"]))
    for g in gaps[:2]:
        suggestions.append(DIM_ADVICE[g["dim"]])
    if not suggestions:
        suggestions.append("各项指标均已达标，建议争取更高层级竞赛或实习，强化差异化优势。")
    return suggestions


def _job_reason(student, job, rule_detail, final_score):
    """生成可解释的本地推荐理由（全部基于真实数据）。"""
    scores = student.get("scores", {}) or {}
    best_dim = max(DIMS, key=lambda d: scores.get(d, 0))
    parts = []
    if rule_detail["major_match"] >= 100:
        parts.append("专业对口")
    elif rule_detail["major_match"] >= 70:
        parts.append("专业相关")
    n_hit = len(rule_detail["matched_skills"])
    if n_hit:
        parts.append("命中 %d 项岗位技能" % n_hit)
    parts.append("「%s」维度突出（%s 分）" % (DIM_NAMES[best_dim], scores.get(best_dim, 0)))
    if student.get("awards"):
        parts.append("有 %d 项获奖经历" % len(student["awards"]))
    if student.get("sci_exp"):
        parts.append("具备科研/大创经历")
    return ("综合适配分 %.1f，%s；五维加权 %.1f，专业匹配 %.0f、技能匹配 %.0f。"
            % (final_score, "，".join(parts), rule_detail["weighted"],
               rule_detail["major_match"], rule_detail["skill_match"]))


def recommend(student, jobs, rf=None):
    """
    对单个学生执行岗位推荐。
    :param student: 学生 dict
    :param jobs: 岗位 list
    :param rf: 已训练的 RandomForestEngine（为 None 时仅用规则引擎）
    :return: 完整推荐结果 dict
    """
    rule = RuleEngine()
    vec = student_features(student)
    rf_pred = rf.predict(vec) if rf else None

    scores = student.get("scores", {}) or {}
    best_dim = max(DIMS, key=lambda d: scores.get(d, 0))
    worst_dim = min(DIMS, key=lambda d: scores.get(d, 0))

    recs = []
    for i, job in enumerate(jobs):
        detail = rule.evaluate(student, job)
        rule_score = detail["rule_score"]
        if rf_pred is not None:
            ml_score = max(0.0, min(100.0, rf_pred[i]))
            final = round(0.70 * rule_score + 0.30 * ml_score, 1)
        else:
            ml_score, final = None, rule_score
        gaps = _dim_gaps(student, job)
        recs.append({
            "job_id": job["id"],
            "job_name": job["name"],
            "job_type": job.get("type", ""),
            "score": final,
            "rule_score": rule_score,
            "ml_score": round(ml_score, 1) if ml_score is not None else None,
            "level": level_of(final),
            "weighted": detail["weighted"],
            "major_match": detail["major_match"],
            "skill_match": detail["skill_match"],
            "matched_skills": detail["matched_skills"],
            "missing_skills": detail["missing_skills"],
            "dim_gaps": gaps,
            "reason": _job_reason(student, job, detail, final),
            "suggestions": _job_suggestions(detail, gaps),
        })

    recs.sort(key=lambda r: r["score"], reverse=True)
    for rank, r in enumerate(recs, 1):
        r["rank"] = rank

    # 能力诊断（学生整体）
    diagnosis = {
        "best_dim": best_dim,
        "best_dim_name": DIM_NAMES[best_dim],
        "worst_dim": worst_dim,
        "worst_dim_name": DIM_NAMES[worst_dim],
        "general_advice": DIM_ADVICE[worst_dim],
        "strengths": [DIM_NAMES[d] for d in DIMS if (scores.get(d, 0) or 0) >= 70],
        "weaknesses": [DIM_NAMES[d] for d in DIMS if (scores.get(d, 0) or 0) < 55],
    }

    result = {
        "student_id": student["id"],
        "name_masked": _mask(student.get("name", "")),
        "major": student.get("major", ""),
        "grade": student.get("grade", ""),
        "scores": scores,
        "skills": student.get("skills", []),
        "awards": student.get("awards", []),
        "sci_exp": student.get("sci_exp", []),
        "ml_enabled": rf is not None,
        "recommendations": recs,
        "diagnosis": diagnosis,
    }
    if rf is not None:
        result["feature_importance"] = [
            {"feature": RF_FEATURE_NAMES[i], "importance": rf.feature_importance[i]}
            for i in range(len(RF_FEATURE_NAMES))
        ]
    return result


def _mask(name):
    if not name:
        return ""
    if len(name) <= 1:
        return name + "*"
    return name[0] + "*" + name[-1]


# ============================================================
# 模块自测：python recommend.py
# ============================================================
if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "data", "jobs.json"), "r", encoding="utf-8") as f:
        demo_jobs = json.load(f)
    with open(os.path.join(here, "data", "students.json"), "r", encoding="utf-8") as f:
        demo_students = json.load(f)

    t0 = time.time()
    forest = build_forest(demo_jobs, cache_path=os.path.join(here, "data", "rf_model.json"))
    print("随机森林训练/加载耗时：%.2f 秒" % (time.time() - t0))

    out = recommend(demo_students[0], demo_jobs, forest)
    print("学生：%s（%s）" % (out["name_masked"], out["major"]))
    for r in out["recommendations"]:
        print("  %s | %-12s | 适配分 %5.1f | 规则 %5.1f | ML %5s | %s"
              % (r["rank"], r["job_name"], r["score"], r["rule_score"],
                 r["ml_score"], r["level"]))
    print("特征重要性 Top5：",
          sorted(out["feature_importance"], key=lambda x: -x["importance"])[:5])
