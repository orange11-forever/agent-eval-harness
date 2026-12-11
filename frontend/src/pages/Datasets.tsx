import { useEffect, useState } from "react";
import {
  AlertCircle, ChevronDown, ChevronRight, Database,
  Filter, Play, Search, Tag,
} from "lucide-react";
import {
  apiDataset, datasetHref, useResource,
  type DatasetCasePreview, type DatasetDetail, type DatasetSummary,
  type Persona, type RunPreset,
} from "../api";
import { integer, shortId } from "../format";
import { Empty, ErrorPanel, Loading } from "../ui";

const personaLabels: Record<Persona, string> = {
  normal: "常规",
  ambiguous: "追问",
  boundary: "边界",
};

function toggleItem<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter(v => v !== item) : [...list, item];
}

function matchesSearch(item: DatasetCasePreview, term: string): boolean {
  if (!term) return true;
  const haystacks = [
    item.id,
    item.title,
    item.category,
    item.reference,
    ...item.tags,
    ...item.turns,
  ];
  return haystacks.some(value => value.toLowerCase().includes(term));
}

function ToolSequence({ names }: { names: string[] }) {
  return names.length > 0 ? (
    <div className="chip-row">
      {names.map((name, index) => <code key={`${name}-${index}`} className="tag">{name}</code>)}
    </div>
  ) : (
    <p className="muted">预期不调用工具</p>
  );
}

function CaseCard({ item, expanded, onToggle }: {
  item: DatasetCasePreview;
  expanded: boolean;
  onToggle: () => void;
}) {
  const firstTurn = item.turns[0] ?? "";
  const caseTools = item.expected_case_tools;
  const turnTools = Object.entries(item.expected_turn_tools ?? {});
  const legacyTools = caseTools === undefined && item.expected_tools.length > 0 ? item.expected_tools : null;
  const summaryTools = caseTools ?? legacyTools ?? [];
  return (
    <article className="case-card">
      <button
        type="button"
        className="case-card-head"
        aria-expanded={expanded}
        onClick={onToggle}
      >
        <span className="case-card-chevron" aria-hidden="true">
          {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </span>
        <div className="case-card-main">
          <div className="case-card-title-row">
            <strong>{item.title}</strong>
            <code className="target-id">{item.id}</code>
            <div className="case-card-badges">
              <span className="tag">{item.category}</span>
              <span className="badge neutral">{personaLabels[item.persona] ?? item.persona}</span>
              <span className="badge neutral">{integer(item.turns.length)} 轮</span>
            </div>
          </div>
          {firstTurn && (
            <p className="case-card-preview">{firstTurn}</p>
          )}
          <div className="case-card-meta-row">
            {item.tags.map(tag => (
              <span key={tag} className="tag">
                <Tag size={10} aria-hidden="true" style={{ marginRight: 4 }} />
                {tag}
              </span>
            ))}
            {caseTools?.length === 0 && <span className="badge neutral">整段对话零工具</span>}
            {summaryTools.length > 0 && (
              <span className="badge neutral">
                工具 {summaryTools.slice(0, 3).join(", ")}
                {summaryTools.length > 3 && ` +${summaryTools.length - 3}`}
              </span>
            )}
            {turnTools.length > 0 && <span className="badge neutral">逐轮工具断言</span>}
            {item.has_output_schema && <span className="badge good">JSON Schema</span>}
            {item.has_answer_pattern && <span className="badge good">正则</span>}
            {item.per_turn_count > 0 && <span className="badge neutral">逐轮: {integer(item.per_turn_count)}</span>}
            {item.rubric_keys.length > 0 && <span className="badge active">Rubric: {integer(item.rubric_keys.length)}</span>}
          </div>
        </div>
      </button>

      {expanded && (
        <div className="case-card-detail">
          <div className="case-detail-block">
            <h4>用户轮次 ({integer(item.turns.length)})</h4>
            <ol className="turn-list">
              {item.turns.map((turn, index) => (
                <li key={index}>
                  <span className="turn-index mono">T{index + 1}</span>
                  <span>{turn}</span>
                </li>
              ))}
            </ol>
          </div>

          <div className="case-detail-grid">
            <div className="case-detail-block">
              <h4>预期工具调用</h4>
              {caseTools && (
                <div>
                  <strong>整段对话</strong>
                  <ToolSequence names={caseTools} />
                </div>
              )}
              {turnTools.map(([turn, names]) => (
                <div key={turn}>
                  <strong>第 {turn} 轮</strong>
                  <ToolSequence names={names} />
                </div>
              ))}
              {legacyTools && <ToolSequence names={legacyTools} />}
              {!caseTools && turnTools.length === 0 && !legacyTools && (
                <p className="muted">{caseTools === null ? "未设置工具断言" : "预览未提供工具断言详情"}</p>
              )}
            </div>

            <div className="case-detail-block">
              <h4>Rubric 维度</h4>
              {item.rubric_keys.length > 0 ? (
                <div className="chip-row">
                  {item.rubric_keys.map(key => (
                    <span key={key} className="tag">{key}</span>
                  ))}
                </div>
              ) : (
                <p className="muted" style={{ fontSize: 12.5 }}>未配置 Rubric 维度</p>
              )}
            </div>
          </div>

          {item.reference && (
            <div className="case-detail-block">
              <h4>参考答案 / 预期要点</h4>
              <p className="case-reference">{item.reference}</p>
            </div>
          )}
        </div>
      )}
    </article>
  );
}

export function DatasetsPage({ selectedId, onStartWithPreset }: {
  selectedId?: string;
  onStartWithPreset: (preset: RunPreset) => void;
}) {
  const datasetsResource = useResource<DatasetSummary[]>("/datasets");
  const datasets = datasetsResource.data ?? [];
  const active = selectedId
    ? datasets.find(ds => ds.id === selectedId)
    : (datasets.find(ds => ds.is_default) ?? datasets[0]);

  const detailResource = useResource<DatasetDetail>(active && active.valid ? apiDataset(active.id) : null);

  const [search, setSearch] = useState("");
  const [categories, setCategories] = useState<string[]>([]);
  const [tags, setTags] = useState<string[]>([]);
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    setSearch("");
    setCategories([]);
    setTags([]);
    setPersonas([]);
    setExpandedIds(new Set());
  }, [active?.id]);

  if (datasetsResource.error) {
    return <ErrorPanel message={datasetsResource.error} retry={datasetsResource.retry} />;
  }
  if (!datasetsResource.data && datasetsResource.loading) {
    return <Loading label="正在读取数据集列表…" />;
  }
  if (datasets.length === 0) {
    return (
      <section className="panel">
        <Empty title="暂无可用数据集" description="未在服务端发现任何数据集定义。" />
      </section>
    );
  }

  const term = search.trim().toLowerCase();
  const detail = detailResource.data;
  const allCases = detail?.cases ?? [];
  const filteredCases = allCases.filter(item =>
    (categories.length === 0 || categories.includes(item.category)) &&
    (tags.length === 0 || tags.some(t => item.tags.includes(t))) &&
    (personas.length === 0 || personas.includes(item.persona)) &&
    matchesSearch(item, term),
  );

  const hasFilters = Boolean(term) || categories.length > 0 || tags.length > 0 || personas.length > 0;
  const clearFilters = () => {
    setSearch("");
    setCategories([]);
    setTags([]);
    setPersonas([]);
  };

  const toggleExpand = (id: string) => {
    setExpandedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const canStart = Boolean(
    active &&
    active.valid &&
    detail &&
    !detailResource.loading &&
    !detailResource.error &&
    filteredCases.length > 0,
  );

  const startWithCurrentFilter = () => {
    if (!active || !canStart) return;
    const preset: RunPreset = { dataset: active.id };
    if (categories.length > 0) preset.categories = categories;
    if (tags.length > 0) preset.tags = tags;
    if (personas.length > 0) preset.personas = personas;
    if (term) preset.case_ids = filteredCases.map(c => c.id);
    onStartWithPreset(preset);
  };

  return (
    <div className="datasets-layout">
      <aside className="panel dataset-list" aria-label="数据集列表">
        <div className="section-head">
          <div>
            <h2>数据集</h2>
            <p>共 {integer(datasets.length)} 个</p>
          </div>
        </div>
        <div className="dataset-list-items">
          {datasets.map(ds => {
            const isCurrent = active?.id === ds.id;
            return (
              <a
                key={ds.id}
                href={datasetHref(ds.id)}
                className="dataset-item"
                aria-current={isCurrent ? "page" : undefined}
              >
                <div className="dataset-item-head">
                  <strong>{ds.title}</strong>
                  <div className="dataset-item-badges">
                    {ds.is_default && <span className="badge active">默认</span>}
                    {!ds.valid && (
                      <span className="badge bad">
                        <AlertCircle size={11} aria-hidden="true" />
                        校验失败
                      </span>
                    )}
                  </div>
                </div>
                {ds.title !== ds.id && <code className="target-id">{ds.id}</code>}
                <div className="dataset-item-meta">
                  <span>{ds.valid ? `${integer(ds.case_count)} 条用例` : "无法加载"}</span>
                  {ds.sha256 && <span className="mono">{shortId(ds.sha256)}</span>}
                </div>
              </a>
            );
          })}
        </div>
      </aside>

      <div className="datasets-main">
        {!active ? (
          <section className="panel">
            <Empty
              title="数据集不存在"
              description={`未找到 ID 为「${selectedId}」的数据集，可从左侧选择其他数据集或返回默认数据集。`}
            >
              <a className="btn quiet" href="#/datasets">查看默认数据集</a>
            </Empty>
          </section>
        ) : (
          <section className="panel">
            <div className="dataset-detail-head">
              <div className="dataset-detail-info">
                <div className="page-bar-title">
                  <Database size={17} aria-hidden="true" className="muted" />
                  <h1>{active.title}</h1>
                  {active.is_default && <span className="badge active">默认</span>}
                  {!active.valid && <span className="badge bad">校验失败</span>}
                </div>
                {active.description && <p className="dataset-detail-desc">{active.description}</p>}
                <div className="dataset-detail-meta">
                  <span className="tag">{active.id}</span>
                  {active.sha256 && <span className="tag">SHA256: {shortId(active.sha256)}</span>}
                  {active.valid && <span className="count">共 {integer(active.case_count)} 条用例</span>}
                </div>
              </div>
              <button
                type="button"
                className="btn primary"
                disabled={!canStart}
                onClick={startWithCurrentFilter}
              >
                <Play size={14} />
                用当前筛选新建评测（{integer(filteredCases.length)} 条）
              </button>
            </div>

            {!active.valid ? (
              <div className="dataset-state-pad">
                <ErrorPanel message={active.error || "该数据集校验失败"} />
              </div>
            ) : detailResource.error ? (
              <div className="dataset-state-pad">
                <ErrorPanel message={detailResource.error} retry={detailResource.retry} />
              </div>
            ) : !detail && detailResource.loading ? (
              <Loading label="正在读取用例明细…" />
            ) : detail ? (
              <>
                <div className="dataset-facets">
                  <div className="dataset-search-row">
                    <label className="search-box dataset-search">
                      <Search size={14} aria-hidden="true" />
                      <input
                        type="search"
                        aria-label="搜索用例 ID、标题或对话内容"
                        placeholder="搜索用例 ID、标题或对话内容"
                        value={search}
                        onChange={ev => setSearch(ev.target.value)}
                      />
                    </label>
                    <div className="dataset-filter-status">
                      <span className="count">
                        显示 {integer(filteredCases.length)} / {integer(allCases.length)} 条
                      </span>
                      {hasFilters && (
                        <button type="button" className="btn ghost" onClick={clearFilters}>
                          清除筛选
                        </button>
                      )}
                    </div>
                  </div>

                  {detail.categories.length > 0 && (
                    <div className="facet-group">
                      <span className="facet-label">
                        <Filter size={12} aria-hidden="true" />类别
                      </span>
                      <div className="chip-row" role="group" aria-label="按类别筛选">
                        {detail.categories.map(cat => (
                          <button
                            key={cat}
                            type="button"
                            className="chip"
                            aria-pressed={categories.includes(cat)}
                            onClick={() => setCategories(prev => toggleItem(prev, cat))}
                          >
                            {cat}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {detail.personas.length > 0 && (
                    <div className="facet-group">
                      <span className="facet-label">用户画像</span>
                      <div className="chip-row" role="group" aria-label="按用户画像筛选">
                        {detail.personas.map(persona => (
                          <button
                            key={persona}
                            type="button"
                            className="chip"
                            aria-pressed={personas.includes(persona)}
                            onClick={() => setPersonas(prev => toggleItem(prev, persona))}
                          >
                            {personaLabels[persona] ?? persona}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {detail.tags.length > 0 && (
                    <div className="facet-group">
                      <span className="facet-label">标签</span>
                      <div className="chip-row" role="group" aria-label="按标签筛选">
                        {detail.tags.map(tag => (
                          <button
                            key={tag}
                            type="button"
                            className="chip"
                            aria-pressed={tags.includes(tag)}
                            onClick={() => setTags(prev => toggleItem(prev, tag))}
                          >
                            {tag}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>

                {filteredCases.length === 0 ? (
                  <Empty title="没有匹配的用例" description="尝试清空搜索词或取消部分筛选条件。">
                    <button type="button" className="btn quiet" onClick={clearFilters}>清除筛选</button>
                  </Empty>
                ) : (
                  <div className="case-card-list">
                    {filteredCases.map(item => (
                      <CaseCard
                        key={item.id}
                        item={item}
                        expanded={expandedIds.has(item.id)}
                        onToggle={() => toggleExpand(item.id)}
                      />
                    ))}
                  </div>
                )}
              </>
            ) : null}
          </section>
        )}
      </div>
    </div>
  );
}
