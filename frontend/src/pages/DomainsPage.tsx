import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type {
  DomainContextResponse,
  DomainListResponse,
  PrimaryDomain,
} from "../api/types";

const DOMAIN_TABS: Array<{ id: PrimaryDomain; label: string }> = [
  { id: "career", label: "Career" },
  { id: "learning", label: "Learning" },
  { id: "projects", label: "Projects" },
  { id: "personal", label: "Personal" },
];

export function DomainsPage() {
  const [activeDomain, setActiveDomain] = useState<PrimaryDomain>("career");
  const [searchQuery, setSearchQuery] = useState("");
  const [includeAi, setIncludeAi] = useState(false);

  const [overview, setOverview] = useState<DomainListResponse | null>(null);
  const [context, setContext] = useState<DomainContextResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const seqRef = useRef(0);

  const loadDomainsData = useCallback(
    async (domain: PrimaryDomain, q: string, ai: boolean, signal?: AbortSignal) => {
      const seq = ++seqRef.current;
      setLoading(true);
      setError(null);
      try {
        const [ov, ctx] = await Promise.all([
          api.listDomains(signal),
          api.getDomainContext(domain, { q: q.trim() || undefined, include_ai: ai }, signal),
        ]);
        if (seq !== seqRef.current) return;
        setOverview(ov);
        setContext(ctx);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (seq !== seqRef.current) return;
        setError(err instanceof ApiError ? err.message : "Failed to load domain intelligence.");
      } finally {
        if (seq === seqRef.current) setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void loadDomainsData(activeDomain, searchQuery, includeAi, controller.signal);
    }, 150);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [activeDomain, searchQuery, includeAi, loadDomainsData]);

  const unclassifiedTotal = overview
    ? overview.unclassified_counts.goal_count +
      overview.unclassified_counts.project_count +
      overview.unclassified_counts.task_count +
      overview.unclassified_counts.memory_count
    : 0;

  const isDomainEmpty =
    context !== null &&
    context.goals.length === 0 &&
    context.projects.length === 0 &&
    context.tasks.length === 0 &&
    context.memories.length === 0;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Domain Intelligence</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            Read-only domain views over your unified identity, goals, projects, tasks, and confirmed memories.
          </p>
        </div>
      </div>

      {overview && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))",
            gap: "0.75rem",
            marginBottom: "1rem",
          }}
        >
          {overview.domains.map((d) => (
            <button
              key={d.domain}
              type="button"
              className="card"
              onClick={() => setActiveDomain(d.domain)}
              style={{
                textAlign: "left",
                cursor: "pointer",
                borderColor: activeDomain === d.domain ? "var(--accent)" : undefined,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong style={{ textTransform: "capitalize" }}>{d.domain}</strong>
                <span className="badge">
                  {d.average_completion_percentage !== null
                    ? `${d.average_completion_percentage}%`
                    : "Not yet measurable"}
                </span>
              </div>
              <div className="muted" style={{ fontSize: "0.82rem", marginTop: "0.4rem" }}>
                {d.goal_count} goals · {d.project_count} projects · {d.task_count} tasks ·{" "}
                {d.blocker_count} blockers
              </div>
            </button>
          ))}
        </div>
      )}

      {unclassifiedTotal > 0 && (
        <div className="card" style={{ marginBottom: "1rem" }}>
          <strong>Unclassified Records ({unclassifiedTotal}):</strong>{" "}
          <span className="muted">
            Unlinked tasks, projects, or memories remain explicitly unclassified and are never silently placed into Personal.
          </span>
        </div>
      )}

      <div
        className="card"
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "0.75rem",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: "1rem",
        }}
      >
        <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }} role="tablist" aria-label="Domain tabs">
          {DOMAIN_TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeDomain === tab.id}
              className={`btn btn-sm${activeDomain === tab.id ? " btn-primary" : ""}`}
              onClick={() => setActiveDomain(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
          <input
            type="search"
            aria-label="Search domain context"
            className="input"
            placeholder="Filter domain context..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            style={{ width: "220px" }}
          />
          <label style={{ display: "flex", alignItems: "center", gap: "0.35rem", fontSize: "0.85rem" }}>
            <input
              type="checkbox"
              checked={includeAi}
              onChange={(e) => setIncludeAi(e.target.checked)}
            />
            AI Advisory
          </label>
        </div>
      </div>

      {error && <div className="alert-error">{error}</div>}

      {loading && <p className="muted">Loading {activeDomain} domain intelligence...</p>}

      {!loading && context && (
        <div style={{ display: "grid", gap: "1rem" }}>
          <section className="card">
            <h2 style={{ marginTop: 0, textTransform: "capitalize" }}>{context.domain} Focus</h2>
            {context.domain_focus.domain === "career" && (
              <div className="muted">
                <div>
                  <strong>Skills:</strong>{" "}
                  {context.domain_focus.skills.length > 0
                    ? context.domain_focus.skills.join(", ")
                    : "None recorded"}
                </div>
                <div>
                  <strong>Target Roles:</strong>{" "}
                  {context.domain_focus.target_roles.length > 0
                    ? context.domain_focus.target_roles.join(", ")
                    : "None explicitly recorded"}
                </div>
                <div>
                  <strong>Credentials:</strong>{" "}
                  {context.domain_focus.certifications_and_credentials.length > 0
                    ? context.domain_focus.certifications_and_credentials.join(", ")
                    : "None recorded"}
                </div>
                {context.domain_focus.identified_skill_gaps.length > 0 && (
                  <div style={{ marginTop: "0.35rem" }}>
                    {context.domain_focus.identified_skill_gaps.map((gap, idx) => (
                      <div key={idx}>
                        <span className="badge">AI-Inferred</span> {gap.detail}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
            {context.domain_focus.domain === "learning" && (
              <div className="muted">
                <div>
                  <strong>Subjects &amp; Courses:</strong>{" "}
                  {context.domain_focus.active_subjects_and_courses.length > 0
                    ? context.domain_focus.active_subjects_and_courses.join(", ")
                    : "None recorded"}
                </div>
                <div>
                  <strong>Evidence-Backed Completed Milestones:</strong>{" "}
                  {context.domain_focus.evidence_backed_milestones}
                </div>
                <div style={{ fontSize: "0.85rem", marginTop: "0.25rem" }}>
                  {context.domain_focus.mastery_disclaimer}
                </div>
                {context.domain_focus.identified_knowledge_gaps.length > 0 && (
                  <div style={{ marginTop: "0.35rem" }}>
                    {context.domain_focus.identified_knowledge_gaps.map((gap, idx) => (
                      <div key={idx}>
                        <span className="badge">AI-Inferred</span> {gap.detail}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
            {context.domain_focus.domain === "projects" && (
              <div className="muted">
                <div>
                  <strong>Projects:</strong> {context.domain_focus.project_count} ·{" "}
                  <strong>Technical Decisions:</strong> {context.domain_focus.technical_decisions_count} ·{" "}
                  <strong>Active Blockers:</strong> {context.domain_focus.active_blockers_count}
                </div>
                <div>
                  <strong>Tech &amp; Resource Refs:</strong>{" "}
                  {context.domain_focus.repository_and_resource_refs.length > 0
                    ? context.domain_focus.repository_and_resource_refs.join(", ")
                    : "None recorded"}
                </div>
              </div>
            )}
            {context.domain_focus.domain === "personal" && (
              <div className="muted">
                <div>
                  <strong>Active Commitments:</strong>{" "}
                  {context.domain_focus.routines_and_commitments_count}
                </div>
                <div style={{ fontSize: "0.85rem", marginTop: "0.25rem" }}>
                  {context.domain_focus.privacy_boundary_note}
                </div>
              </div>
            )}
          </section>

          {isDomainEmpty ? (
            <section className="card">
              <p className="muted" style={{ margin: 0 }}>
                No goals, projects, tasks, or confirmed memories are currently associated with the{" "}
                <strong>{context.domain}</strong> domain.
              </p>
            </section>
          ) : (
            <div className="grid-two">
              <section className="card">
                <h3 style={{ marginTop: 0 }}>Goals ({context.goals.length})</h3>
                {context.goals.length === 0 ? (
                  <p className="muted">No active goals in this domain.</p>
                ) : (
                  <div className="list-stack">
                    {context.goals.map((g) => (
                      <div key={g.id} className="list-row">
                        <div>
                          <strong>{g.title}</strong>
                          <div className="muted" style={{ fontSize: "0.82rem" }}>
                            {g.status} · {g.priority}
                          </div>
                        </div>
                        <span className="badge">
                          {g.measurable &&
                          g.completion_percentage !== null &&
                          g.completion_percentage !== undefined
                            ? `${g.completion_percentage}%`
                            : "Not yet measurable"}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="card">
                <h3 style={{ marginTop: 0 }}>Blockers ({context.blockers.length})</h3>
                {context.blockers.length === 0 ? (
                  <p className="muted">No blockers detected.</p>
                ) : (
                  <div className="list-stack">
                    {context.blockers.map((b) => (
                      <div key={`${b.entity_type}-${b.entity_id}`} className="list-row">
                        <div>
                          <strong>{b.title}</strong>
                          <div className="muted" style={{ fontSize: "0.82rem" }}>
                            {b.reason}
                          </div>
                        </div>
                        <span className="badge badge-danger">{b.severity}</span>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}

          <div className="grid-two">
            <section className="card">
              <h3 style={{ marginTop: 0 }}>
                Deterministic Observations ({context.deterministic_observations.length})
              </h3>
              {context.deterministic_observations.length === 0 ? (
                <p className="muted">No deterministic observations available.</p>
              ) : (
                <div className="list-stack">
                  {context.deterministic_observations.map((obs, idx) => (
                    <div key={idx} className="list-row">
                      <div>
                        <span className="badge badge-success">Deterministic Fact</span>{" "}
                        <strong>{obs.title}</strong>
                        <div className="muted" style={{ fontSize: "0.85rem", marginTop: "0.2rem" }}>
                          {obs.detail}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="card">
              <h3 style={{ marginTop: 0 }}>
                AI Advisory Recommendations ({context.ai_recommendations.length})
              </h3>
              {context.provider_status === "not_requested" ? (
                <p className="muted">Enable &quot;AI Advisory&quot; to request model recommendations.</p>
              ) : context.provider_status === "unavailable_fallback_deterministic" ? (
                <p className="muted">
                  AI model unavailable; showing deterministic domain facts only.
                </p>
              ) : context.ai_recommendations.length === 0 ? (
                <p className="muted">No AI recommendations returned.</p>
              ) : (
                <div className="list-stack">
                  {context.ai_recommendations.map((rec, idx) => (
                    <div key={idx} className="list-row">
                      <div>
                        <span className="badge">AI-Inferred</span> <strong>{rec.title}</strong>
                        <div className="muted" style={{ fontSize: "0.85rem", marginTop: "0.2rem" }}>
                          {rec.detail}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>

          <section className="card">
            <h3 style={{ marginTop: 0 }}>
              Missing Information ({context.missing_information.length})
            </h3>
            {context.missing_information.length === 0 ? (
              <p className="muted">No missing information gaps reported.</p>
            ) : (
              <ul style={{ margin: 0, paddingLeft: "1.2rem" }}>
                {context.missing_information.map((m, idx) => (
                  <li key={idx} className="muted">
                    <strong>{m.area}:</strong> {m.reason}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
