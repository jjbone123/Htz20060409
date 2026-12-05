/* ===== 岗位推荐（学生 → 岗位，反向匹配 + 能力诊断） ===== */
(function () {
  'use strict';
  const { esc, toast, API, openPrintWindow } = window.App;

  const DIM_NAMES = { academic: '学业', honor: '荣誉', practice: '实践', sci: '科创', quality: '综合素质' };
  const DIMS = ['academic', 'honor', 'practice', 'sci', 'quality'];
  const LEVEL_CLASS = { '强烈推荐': 'lv1', '推荐': 'lv2', '可考虑': 'lv3', '谨慎选择': 'lv4' };

  let lastData = null;

  function sidFromHash() {
    const m = location.hash.match(/[?&]sid=([^&]+)/);
    return m ? decodeURIComponent(m[1]) : null;
  }

  // ---------- 雷达图 ----------
  function renderRadar(data) {
    const el = document.getElementById('rec-radar');
    if (!el || typeof echarts === 'undefined') return;
    const chart = echarts.init(el);
    chart.setOption({
      tooltip: {},
      radar: {
        indicator: DIMS.map(k => ({ name: DIM_NAMES[k], max: 100 })),
        radius: '66%',
        splitArea: { areaStyle: { color: ['#f4f8fe', '#eef3fb'] } },
        axisName: { color: '#33527f' },
      },
      series: [{
        type: 'radar',
        data: [{
          value: DIMS.map(k => data.scores[k] != null ? data.scores[k] : 0),
          name: '能力得分',
          areaStyle: { color: 'rgba(23,105,224,.22)' },
          lineStyle: { color: '#1769e0', width: 2 },
          itemStyle: { color: '#1769e0' },
        }],
      }],
    });
    window.__charts.push(chart);
  }

  // ---------- 特征重要性条形图 ----------
  function renderImportance(data) {
    const el = document.getElementById('rec-importance');
    if (!el || typeof echarts === 'undefined' || !data.feature_importance) return;
    const rows = data.feature_importance.slice().sort((a, b) => a.importance - b.importance);
    const chart = echarts.init(el);
    chart.setOption({
      grid: { left: 90, right: 40, top: 10, bottom: 20 },
      tooltip: { formatter: p => p.name + '：' + (p.value * 100).toFixed(1) + '%' },
      xAxis: { type: 'value', axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
      yAxis: { type: 'category', data: rows.map(r => r.feature), axisLine: { lineStyle: { color: '#8a99ab' } } },
      series: [{
        type: 'bar', data: rows.map(r => r.importance), barWidth: 13,
        itemStyle: {
          borderRadius: [0, 6, 6, 0],
          color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
            { offset: 0, color: '#1769e0' }, { offset: 1, color: '#00b4d8' }]),
        },
      }],
    });
    window.__charts.push(chart);
  }

  // ---------- 单个岗位卡片 ----------
  function jobCard(r) {
    const lvlCls = LEVEL_CLASS[r.level] || 'lv4';
    const skillsHit = (r.matched_skills || []).map(s =>
      '<span class="tag skill-hit">' + esc(s) + '</span>').join('');
    const skillsMiss = (r.missing_skills || []).map(s =>
      '<span class="tag skill-miss">' + esc(s) + '</span>').join('');
    const ml = r.ml_score != null ? r.ml_score : '—';
    return (
      '<div class="result-row">' +
      '<div class="rr-top">' +
      '<span class="rank-no' + (r.rank === 1 ? ' top' : '') + '">' + r.rank + '</span>' +
      '<span class="rr-name">' + esc(r.job_name) + '</span>' +
      '<span class="tag">' + esc(r.job_type) + '</span>' +
      '<span class="lvl ' + lvlCls + '">' + esc(r.level) + '</span>' +
      '<span style="margin-left:auto"></span>' +
      '<div class="fit-bar"><i style="width:' + Math.max(2, r.score) + '%"></i></div>' +
      '<b class="num" style="color:#1769e0;font-size:18px">' + esc(r.score) + '</b>' +
      '</div>' +
      '<div class="mini-stats">' +
      '<span class="ms-item">规则适配分 <b>' + esc(r.rule_score) + '</b></span>' +
      '<span class="ms-item">随机森林预测 <b>' + esc(ml) + '</b></span>' +
      '<span class="ms-item">五维加权 <b>' + esc(r.weighted) + '</b></span>' +
      '<span class="ms-item">专业匹配 <b>' + esc(r.major_match) + '</b></span>' +
      '<span class="ms-item">技能匹配 <b>' + esc(r.skill_match) + '</b></span>' +
      '</div>' +
      '<div class="rec-block-title">技能匹配（命中 / 缺失）</div>' +
      '<div class="tag-list">' + (skillsHit || '<span style="color:#8a99ab">暂无命中</span>') + skillsMiss + '</div>' +
      '<div class="rec-block-title">推荐理由</div>' +
      '<div class="rr-reason">' + esc(r.reason) + '</div>' +
      '<div class="rec-block-title">提升建议</div>' +
      '<ul class="sug-list">' + r.suggestions.map(s => '<li>' + esc(s) + '</li>').join('') + '</ul>' +
      '</div>');
  }

  // ---------- 渲染完整结果 ----------
  function renderResult(data) {
    const box = document.getElementById('rec-result');
    const diag = data.diagnosis;
    const tags = (arr, cls) => (arr || []).map(x => '<span class="tag ' + cls + '">' + esc(x) + '</span>').join('') || '<span style="color:#8a99ab">无</span>';

    box.innerHTML =
      '<div class="card">' +
      '<div class="card-title">学生能力画像</div>' +
      '<div class="profile-head">' +
      '<div class="profile-info">' +
      '<p class="pi-row"><b style="font-size:16px">' + esc(data.name_masked) + '</b>　<span class="tag">' + esc(data.major) + ' · ' + esc(data.grade) + '</span></p>' +
      '<div class="score-grid" style="margin:10px 0">' +
      DIMS.map(k => '<div class="score-cell"><div class="sc-num">' + esc(data.scores[k] != null ? data.scores[k] : '—') + '</div><div class="sc-name">' + esc(DIM_NAMES[k]) + '</div></div>').join('') +
      '</div>' +
      '<div class="rec-block-title">掌握技能</div><div class="tag-list">' + tags(data.skills, '') + '</div>' +
      '</div>' +
      '<div id="rec-radar" class="rec-radar"></div>' +
      '</div>' +
      '<div class="btn-row no-print"><span class="spacer"></span><button class="btn btn-primary" id="rec-print">打印 / 导出推荐报告</button></div>' +
      '</div>' +

      '<div class="card">' +
      '<div class="card-title">岗位推荐结果 <span class="tag">按适配分降序 · 共 ' + data.recommendations.length + ' 个岗位</span></div>' +
      (data.ml_enabled
        ? '<div class="match-tip ok-tip">双引擎融合：最终适配分 = 0.7×规则加权评分 + 0.3×随机森林预测分</div>'
        : '<div class="match-tip warn">随机森林未启用，仅使用规则加权评分</div>') +
      data.recommendations.map(jobCard).join('') +
      '</div>' +

      '<div class="card">' +
      '<div class="card-title">能力诊断</div>' +
      '<div class="diag-grid">' +
      '<div class="diag-cell"><h4>优势维度</h4><div class="tag-list">' + tags(diag.strengths, 'skill-hit') + '</div></div>' +
      '<div class="diag-cell"><h4>待提升维度</h4><div class="tag-list">' + tags(diag.weaknesses, 'skill-miss') + '</div></div>' +
      '</div>' +
      '<p class="pi-row" style="margin-top:12px;color:#33475b"><b>总体建议：</b>' + esc(diag.general_advice) + '</p>' +
      '</div>' +

      (data.feature_importance
        ? '<div class="card"><div class="card-title">随机森林特征重要性 <span class="tag">模型可解释性</span></div><div id="rec-importance"></div></div>'
        : '');

    renderRadar(data);
    renderImportance(data);
    document.getElementById('rec-print').onclick = () => printReport(data);
  }

  // ---------- 打印报告（独立自包含窗口） ----------
  function printReport(data) {
    const rows = data.recommendations.map(r =>
      '<tr><td>' + r.rank + '</td><td>' + esc(r.job_name) + '</td><td>' + esc(r.level) +
      '</td><td>' + r.score + '</td><td>' + esc(r.matched_skills.join('、') || '—') +
      '</td><td>' + esc(r.missing_skills.join('、') || '—') + '</td></tr>').join('');
    const html =
      '<!DOCTYPE html><html><head><meta charset="utf-8"><title>岗位推荐报告</title>' +
      '<style>body{font-family:"Microsoft YaHei";padding:32px;color:#1f2d3d}h2{color:#0f2557}' +
      'table{border-collapse:collapse;width:100%;margin-top:14px;font-size:13px}th,td{border:1px solid #cbd5e1;padding:7px 9px;text-align:left}' +
      'th{background:#f4f7fc}.meta{font-size:13px;color:#5a6b7f;line-height:1.9}.tip{font-size:12px;color:#8a99ab;margin-top:24px}</style></head><body>' +
      '<h2>岗位智能推荐报告</h2>' +
      '<div class="meta">学生：' + esc(data.name_masked) + '　|　专业：' + esc(data.major) + '　|　年级：' + esc(data.grade) + '<br>' +
      '五维得分：' + DIMS.map(k => DIM_NAMES[k] + ' ' + data.scores[k]).join('　') + '</div>' +
      '<table><tr><th>排名</th><th>推荐岗位</th><th>推荐等级</th><th>适配分</th><th>命中技能</th><th>待补技能</th></tr>' + rows + '</table>' +
      '<div class="tip">本报告由「轻量化 AI 驱动校园人才快速筛选系统」生成 · 规则加权评分 + 随机森林双引擎</div>' +
      '</body></html>';
    const w = openPrintWindow(html);
    if (w) setTimeout(() => w.print(), 500);
  }

  // ---------- 加载推荐 ----------
  async function analyze(sid) {
    if (!sid) { toast('请先选择学生', 'err'); return; }
    const btn = document.getElementById('rec-run');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span>正在分析…';
    try {
      const r = await API.get('/api/recommend/' + encodeURIComponent(sid));
      lastData = r.data;
      renderResult(lastData);
      toast('分析完成：最推荐「' + lastData.recommendations[0].job_name + '」', 'ok');
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      btn.disabled = false;
      btn.textContent = '开始分析';
    }
  }

  // ---------- 页面入口 ----------
  window.Recommend = {
    render: async function () {
      const body = document.getElementById('page-body');
      body.innerHTML = '<div class="loading"><span class="spinner"></span>正在加载学生…</div>';
      let students = [];
      try {
        const r = await API.get('/api/students');
        students = r.data;
      } catch (e) {
        if (body.isConnected) body.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
        return;
      }
      if (!body.isConnected) return;
      const preset = sidFromHash();
      body.innerHTML =
        '<div class="card">' +
        '<div class="card-title">选择分析对象</div>' +
        '<div class="form-grid">' +
        '<div class="field"><label>学生 *</label><select id="rec-student">' +
        '<option value="">—— 请选择学生 ——</option>' +
        students.map(s => '<option value="' + esc(s.id) + '">' +
          esc(s.name_masked) + '（' + esc(s.major) + ' · ' + esc(s.grade) + '）</option>').join('') +
        '</select></div>' +
        '<div class="field"><label>&nbsp;</label><button class="btn btn-primary" id="rec-run" style="width:100%">开始分析</button></div>' +
        '</div>' +
        '</div>' +
        '<div id="rec-result"></div>';

      const sel = document.getElementById('rec-student');
      if (preset && students.some(s => s.id === preset)) sel.value = preset;
      document.getElementById('rec-run').onclick = () => analyze(sel.value);
      sel.onchange = () => { if (lastData) lastData = null; };
      if (preset && students.some(s => s.id === preset)) analyze(preset);
    },
  };
})();
