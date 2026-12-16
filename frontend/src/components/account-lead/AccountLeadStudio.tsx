import type { ProjectQueueItem, TaxonomySkill, ThreadItem } from "../../types";
import { ApprovalsView } from "./ApprovalsView";
import { ClientBriefsView } from "./ClientBriefsView";
import { IntakeThreadWorkspace } from "./IntakeThreadWorkspace";

interface AccountLeadStudioProps {
  activePage: string;
  threads: ThreadItem[];
  activeThreadId: string | null;
  onSelectThread: (threadId: string) => void;
  onCreateThread: () => Promise<void>;
  projects: ProjectQueueItem[];
  skillsCatalog: TaxonomySkill[];
  onRefreshAll: () => Promise<ProjectQueueItem[]>;
  onNavigate: (pageId: string) => void;
  onJumpToSM: (projectId: string, requestId: string) => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function AccountLeadStudio({
  activePage,
  threads,
  activeThreadId,
  onSelectThread,
  onCreateThread,
  projects,
  skillsCatalog,
  onRefreshAll,
  onNavigate,
  onJumpToSM,
  onToast,
}: AccountLeadStudioProps) {
  if (activePage === "approvals") {
    return (
      <ApprovalsView
        projects={projects}
        onRefreshAll={() => {
          onRefreshAll();
        }}
        onToast={onToast}
      />
    );
  }

  if (activePage === "briefs") {
    return (
      <ClientBriefsView
        projects={projects}
        onRefreshAll={() => {
          onRefreshAll();
        }}
        onToast={onToast}
      />
    );
  }

  return (
    <IntakeThreadWorkspace
      threads={threads}
      activeThreadId={activeThreadId}
      onSelectThread={onSelectThread}
      onCreateThread={onCreateThread}
      projects={projects}
      skillsCatalog={skillsCatalog}
      onRefreshAll={onRefreshAll}
      onJumpToApprovals={() => onNavigate("approvals")}
      onJumpToSM={onJumpToSM}
      onToast={onToast}
    />
  );
}
