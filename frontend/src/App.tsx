import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api/client";
import { AccountLeadStudio } from "./components/account-lead/AccountLeadStudio";
import { Sidebar } from "./components/layout/Sidebar";
import { TopBar } from "./components/layout/TopBar";
import { LeadershipStudio } from "./components/leadership/LeadershipStudio";
import { SpecialistStudio } from "./components/specialist/SpecialistStudio";
import { StaffingManagerStudio } from "./components/staffing-manager/StaffingManagerStudio";
import type { DrawerTab } from "./components/staffing-manager/RequestDrawer";
import { extractUrgentItems } from "./state/urgent";
import { CommandPalette } from "./components/ui/CommandPalette";
import { Toast, type ToastMessage } from "./components/ui/Toast";
import { PERSONAS } from "./state/personas";
import type {
  AccountRole,
  DemoScenario,
  HealthInfo,
  ProjectQueueItem,
  TaxonomySkill,
  ThreadItem,
} from "./types";

function initialDeepLink(): {
  role: AccountRole;
  page: string | null;
  projectId: string | null;
  requestId: string | null;
  threadId: string | null;
} {
  const params = new URLSearchParams(window.location.search);
  const qRole = (params.get("role") || "").toLowerCase();
  const h = window.location.hash.replace("#", "").toLowerCase();
  const raw = qRole || h;
  const role: AccountRole =
    raw === "sm" || raw === "al" || raw === "staff" || raw === "lead" ? raw : "al";
  const qPage = (params.get("page") || "").toLowerCase();
  const validPages = new Set(PERSONAS[role].nav.map((n) => n.id));
  return {
    role,
    page: qPage && validPages.has(qPage) ? qPage : null,
    projectId: params.get("project"),
    requestId: params.get("request"),
    threadId: params.get("thread"),
  };
}

export default function App() {
  const bootLink = useMemo(() => initialDeepLink(), []);
  const [account, setAccount] = useState<AccountRole>(bootLink.role);
  const [activePage, setActivePage] = useState<string>(() => bootLink.page || PERSONAS[bootLink.role].defaultPage);
  const [specialistPerson, setSpecialistPerson] = useState<{ id: string; name: string }>({
    id: "P-ALICE",
    name: "Alice Martin",
  });

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [projects, setProjects] = useState<ProjectQueueItem[]>([]);
  const [threads, setThreads] = useState<ThreadItem[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(bootLink.threadId);
  const [skillsCatalog, setSkillsCatalog] = useState<TaxonomySkill[]>([]);
  const [openAlertsCount, setOpenAlertsCount] = useState(0);
  const [specialistPendingCount, setSpecialistPendingCount] = useState(0);
  const [refreshTick, setRefreshTick] = useState(0);

  const [smDrawerTarget, setSmDrawerTarget] = useState<{
    projectId: string;
    requestId: string;
    tab?: DrawerTab;
  } | null>(() =>
    bootLink.role === "sm" && bootLink.projectId && bootLink.requestId
      ? { projectId: bootLink.projectId, requestId: bootLink.requestId, tab: "plans" }
      : null
  );
  const [cmdOpen, setCmdOpen] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [toast, setToast] = useState<ToastMessage | null>(null);

  const showToast = useCallback((text: string, kind: "ok" | "error" = "ok") => {
    const id = Date.now();
    setToast({ id, text, kind });
    setTimeout(() => {
      setToast((curr) => (curr?.id === id ? null : curr));
    }, 3200);
  }, []);

  const refreshSeqRef = useRef(0);
  const sseDebounceRef = useRef<number | null>(null);

  const refreshAll = useCallback(async (): Promise<ProjectQueueItem[]> => {
    const seq = ++refreshSeqRef.current;
    const needDashboard = account === "lead" || account === "sm";
    const needSpecialistInbox = account === "staff";
    const [hRes, qRes, tRes, dRes, spRes] = await Promise.allSettled([
      api.getHealth(),
      api.getQueue({ includeInternalBriefs: account !== "al" }),
      api.listThreads(),
      needDashboard ? api.getDashboard() : Promise.resolve(null),
      needSpecialistInbox ? api.getSpecialistInbox(specialistPerson.id) : Promise.resolve(null),
    ]);

    // Drop stale out-of-order responses if a newer refresh already started
    if (seq !== refreshSeqRef.current) {
      return [];
    }

    if (hRes.status === "fulfilled") setHealth(hRes.value);
    let latestProjects: ProjectQueueItem[] = [];
    if (qRes.status === "fulfilled") {
      latestProjects = qRes.value.projects;
      setProjects(latestProjects);
    }
    if (tRes.status === "fulfilled") {
      setThreads(tRes.value.threads);
      setActiveThreadId((curr) => {
        if (curr && tRes.value.threads.some((t) => t.id === curr)) return curr;
        return tRes.value.threads[0]?.id ?? null;
      });
    }
    if (dRes.status === "fulfilled" && dRes.value) {
      setOpenAlertsCount(dRes.value.alerts.filter((a) => a.status === "open").length);
    }
    if (spRes.status === "fulfilled" && spRes.value) {
      setSpecialistPendingCount(
        spRes.value.allocations.filter((a) => a.status === "proposed").length
      );
    }
    setRefreshTick((n) => n + 1);
    return latestProjects;
  }, [account, specialistPerson.id]);

  // Keep latest refreshAll in a ref so EventSource only reconnects when R9 `account` changes
  const refreshAllRef = useRef(refreshAll);
  useEffect(() => {
    refreshAllRef.current = refreshAll;
  }, [refreshAll]);

  // Load canonical skills taxonomy once for form dropdowns
  useEffect(() => {
    api
      .getTaxonomySkills()
      .then((res) => setSkillsCatalog(res.skills))
      .catch(() => {});
  }, []);

  // Trigger refresh when account or selected specialist changes
  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  // Role-scoped SSE live stream with 200ms burst debouncing
  useEffect(() => {
    const es = new EventSource(`/api/events/stream?role=${account}`);
    es.onopen = () => setSseConnected(true);
    es.onerror = () => setSseConnected(false);
    es.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        if (parsed.type && parsed.type !== "connected") {
          const d = parsed.payload || parsed.data || {};
          if (parsed.type === "plan_ready_for_al" && d.customer_name) {
            showToast(`✅ Équipe OK sur ${d.customer_name} — prêt dans Plans à valider !`);
          } else if (parsed.type === "plan_confirmed" && d.customer_name) {
            const team = Array.isArray(d.person_names) ? ` (${d.person_names.join(", ")})` : "";
            showToast(`🎉 Staffing confirmé : ${d.customer_name}${team} !`);
          } else if (parsed.type === "briefs_generated") {
            showToast("✨ Briefs cloisonnés (Client + Mission) prêts !");
          }
          if (sseDebounceRef.current !== null) {
            window.clearTimeout(sseDebounceRef.current);
          }
          sseDebounceRef.current = window.setTimeout(() => {
            sseDebounceRef.current = null;
            refreshAllRef.current();
          }, 200);
        }
      } catch {
        /* ignore keepalive */
      }
    };
    return () => {
      if (sseDebounceRef.current !== null) {
        window.clearTimeout(sseDebounceRef.current);
        sseDebounceRef.current = null;
      }
      es.close();
    };
  }, [account, showToast]);

  // Global ⌘K / Ctrl+K shortcut
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((o) => !o);
      }
      if (e.key === "Escape") {
        setCmdOpen(false);
        setSmDrawerTarget(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleSwitchAccount = useCallback((role: AccountRole, page?: string) => {
    setAccount(role);
    setActivePage(page || PERSONAS[role].defaultPage);
    setSmDrawerTarget(null);
    window.history.replaceState(null, "", `${window.location.pathname}#${role}`);
  }, []);

  const handleCreateThread = useCallback(async () => {
    try {
      const created = await api.createThread();
      await refreshAll();
      setActiveThreadId(created.thread_id);
      setAccount("al");
      setActivePage("threads");
      showToast("Nouveau thread intake créé !");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Erreur création thread", "error");
    }
  }, [refreshAll, showToast]);

  const handleResetDemo = useCallback(
    async (scenario: DemoScenario) => {
      setResetting(true);
      try {
        await api.resetDemo(scenario);
        setSmDrawerTarget(null);
        setActiveThreadId(null);
        await refreshAll();
        showToast(`Scénario démo « ${scenario} » réinitialisé (420 profils) !`);
      } catch (err) {
        showToast(err instanceof Error ? err.message : "Erreur reset démo", "error");
      } finally {
        setResetting(false);
      }
    },
    [refreshAll, showToast]
  );

  // Live computed counters for sidebar & top-right account switcher
  const smUrgentCount = useMemo(() => extractUrgentItems(projects).length, [projects]);
  const smQueueCount = useMemo(
    () =>
      projects
        .filter((p) => p.commercial_stage !== "cancelled")
        .flatMap((p) => p.requests)
        .filter((r) => r.status !== "cancelled").length,
    [projects]
  );
  const alApprovalsCount = useMemo(
    () =>
      projects
        .filter((p) => p.commercial_stage !== "cancelled")
        .flatMap((p) => p.requests)
        .filter((r) => r.status !== "cancelled")
        .flatMap((r) => r.plans || [])
        .filter((pl) => pl.al_approval_status === "sent_to_al").length,
    [projects]
  );
  const pendingSpecialists = useMemo(() => {
    const map = new Map<string, { id: string; name: string; count: number; customers: string[] }>();
    for (const p of projects) {
      if (p.commercial_stage === "cancelled") continue;
      for (const r of p.requests) {
        if (r.status === "cancelled") continue;
        for (const a of r.allocations || []) {
          if (a.status === "proposed" && a.staff_approval_status === "pending") {
            const cur = map.get(a.person_id) ?? {
              id: a.person_id,
              name: a.person_name || a.person_id,
              count: 0,
              customers: [],
            };
            cur.count += 1;
            if (p.customer_name && !cur.customers.includes(p.customer_name)) {
              cur.customers.push(p.customer_name);
            }
            map.set(a.person_id, cur);
          }
        }
      }
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  }, [projects]);
  const totalPendingStaffNotifs = useMemo(
    () => pendingSpecialists.reduce((acc, s) => acc + s.count, 0),
    [pendingSpecialists]
  );

  const sidebarBadges = useMemo(
    () => ({
      threads: { count: threads.length, urgent: false },
      approvals: { count: alApprovalsCount, urgent: alApprovalsCount > 0 },
      triage: { count: smQueueCount, urgent: false },
      actions: { count: smUrgentCount, urgent: smUrgentCount > 0 },
      inbox: { count: specialistPendingCount, urgent: specialistPendingCount > 0 },
      alerts: { count: openAlertsCount, urgent: openAlertsCount > 0 },
    }),
    [threads.length, alApprovalsCount, smQueueCount, smUrgentCount, specialistPendingCount, openAlertsCount]
  );

  const roleBadges: Record<AccountRole, number> = {
    al: alApprovalsCount,
    sm: smUrgentCount,
    staff: totalPendingStaffNotifs,
    lead: openAlertsCount,
  };

  return (
    <div className="flex h-screen overflow-hidden bg-[#FAF9F5] text-[#141413]">
      <Sidebar
        account={account}
        activePage={activePage}
        onNavigate={(pageId) => {
          setActivePage(pageId);
          setSmDrawerTarget(null);
        }}
        badges={sidebarBadges}
        sseConnected={sseConnected}
        health={health}
        onNewThread={handleCreateThread}
      />

      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopBar
          account={account}
          activePage={activePage}
          specialistPerson={specialistPerson}
          pendingSpecialists={pendingSpecialists}
          roleBadges={roleBadges}
          resetting={resetting}
          onSwitchAccount={handleSwitchAccount}
          onSelectSpecialist={(person) => {
            setSpecialistPerson(person);
            showToast(`Connecté en tant que ${person.name}`);
          }}
          onResetDemo={handleResetDemo}
          onOpenCmd={() => setCmdOpen(true)}
        />

        <div
          className={`flex-1 overflow-y-auto ${
            account === "al" && activePage === "threads" ? "p-4" : "px-6 py-5 pb-12"
          }`}
        >
          {account === "al" && (
            <AccountLeadStudio
              activePage={activePage}
              threads={threads}
              activeThreadId={activeThreadId}
              onSelectThread={setActiveThreadId}
              onCreateThread={handleCreateThread}
              projects={projects}
              skillsCatalog={skillsCatalog}
              onRefreshAll={refreshAll}
              onNavigate={setActivePage}
              onJumpToSM={(projectId, requestId) => {
                handleSwitchAccount("sm", "triage");
                setSmDrawerTarget({ projectId, requestId, tab: "plans" });
              }}
              onToast={showToast}
            />
          )}

          {account === "sm" && (
            <StaffingManagerStudio
              activePage={activePage}
              projects={projects}
              skillsCatalog={skillsCatalog}
              selectedTarget={smDrawerTarget}
              onSelectTarget={setSmDrawerTarget}
              onImpersonateSpecialist={(person) => {
                setSpecialistPerson(person);
                handleSwitchAccount("staff", "inbox");
                showToast(`Connecté en tant que ${person.name}`);
              }}
              onRefreshAll={() => {
                refreshAll();
              }}
              onToast={showToast}
            />
          )}

          {account === "staff" && (
            <SpecialistStudio
              activePage={activePage}
              personId={specialistPerson.id}
              refreshTick={refreshTick}
              onRefreshAll={() => {
                refreshAll();
              }}
              onToast={showToast}
            />
          )}

          {account === "lead" && (
            <LeadershipStudio
              activePage={activePage}
              refreshTick={refreshTick}
              onRefreshAll={() => {
                refreshAll();
              }}
              onToast={showToast}
            />
          )}
        </div>
      </main>

      <CommandPalette
        open={cmdOpen}
        onClose={() => setCmdOpen(false)}
        projects={projects}
        onSwitchAccount={handleSwitchAccount}
        onOpenRequest={(projectId, requestId) =>
          setSmDrawerTarget({ projectId, requestId, tab: "plans" })
        }
      />

      <Toast toast={toast} />
    </div>
  );
}
