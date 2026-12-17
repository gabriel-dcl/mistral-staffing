import { useEffect, useRef, useState } from "react";
import { ChevronDown, RotateCcw, Search } from "lucide-react";
import type { AccountRole, DemoScenario } from "../../types";
import { PAGE_TITLES, PERSONAS, QUICK_SPECIALISTS, initialsFromName } from "../../state/personas";

export interface PendingSpecialistHint {
  id: string;
  name: string;
  count: number;
  customers: string[];
}

interface TopBarProps {
  account: AccountRole;
  activePage: string;
  specialistPerson: { id: string; name: string };
  pendingSpecialists: PendingSpecialistHint[];
  roleBadges: Record<AccountRole, number>;
  resetting: boolean;
  onSwitchAccount: (role: AccountRole, page?: string) => void;
  onSelectSpecialist: (person: { id: string; name: string }) => void;
  onResetDemo: (scenario: DemoScenario) => void;
  onOpenCmd: () => void;
}

export function TopBar({
  account,
  activePage,
  specialistPerson,
  pendingSpecialists,
  roleBadges,
  resetting,
  onSwitchAccount,
  onSelectSpecialist,
  onResetDemo,
  onOpenCmd,
}: TopBarProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const [title, subtitle] = PAGE_TITLES[activePage] || ["Mistral Staffing", ""];
  const currentPersona = PERSONAS[account];
  const displayName = account === "staff" ? specialistPerson.name : currentPersona.name;
  const displayInitials =
    account === "staff" ? initialsFromName(specialistPerson.name) : currentPersona.initials;
  const displayRole = account === "staff" ? "Specialist" : currentPersona.title;

  const otherRolesPending = (["al", "sm", "staff", "lead"] as AccountRole[])
    .filter((r) => r !== account)
    .reduce((acc, r) => acc + (roleBadges[r] || 0), 0);

  return (
    <header className="z-20 flex h-[60px] shrink-0 items-center justify-between gap-4 border-b border-[#E6E2D8] bg-[#FAF9F5]/90 px-6 backdrop-blur-md">
      <div className="flex min-w-0 items-baseline gap-2.5">
        <h1 className="font-display shrink-0 text-[18px] font-bold text-[#141413]">{title}</h1>
        {subtitle && (
          <span className="hidden truncate text-[12.5px] text-[#6C6962] lg:inline">{subtitle}</span>
        )}
      </div>

      <div className="relative flex items-center gap-2.5" ref={wrapRef}>
        <button
          type="button"
          onClick={onOpenCmd}
          className="hidden items-center gap-2 rounded-[9px] border border-[#E6E2D8] bg-white px-2.5 py-1.5 text-[12px] text-[#6C6962] transition hover:border-[#D2CDC0] hover:text-[#141413] sm:inline-flex"
        >
          <Search className="h-3.5 w-3.5" />
          <span>Rechercher...</span>
          <kbd className="font-mono-num rounded border border-[#E6E2D8] bg-[#F6F4EE] px-1 py-0.5 text-[10px]">
            ⌘K
          </kbd>
        </button>

        {/* Top-Right Account & Demo Persona Switcher */}
        <button
          type="button"
          onClick={() => setMenuOpen((o) => !o)}
          className={`flex items-center gap-2.5 rounded-full border bg-white py-1 pl-1.5 pr-3 transition ${
            menuOpen
              ? "border-[#FA500F] shadow-[0_0_0_3px_rgba(250,80,15,0.12)]"
              : "border-[#E6E2D8] hover:border-[#D2CDC0] hover:shadow-sm"
          }`}
        >
          <span
            className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-[11px] font-bold text-white ${currentPersona.avatarBg}`}
          >
            {displayInitials}
          </span>
          <span className="text-left leading-tight">
            <span className="block text-[12.5px] font-semibold text-[#141413]">{displayName}</span>
            <span className="block text-[10.5px] text-[#6C6962]">{displayRole}</span>
          </span>
          {otherRolesPending > 0 && (
            <span
              title={`${otherRolesPending} notification(s) sur d'autres comptes`}
              className="font-mono-num rounded-full bg-[#FA500F] px-1.5 py-0.5 text-[10px] font-bold text-white"
            >
              {otherRolesPending}
            </span>
          )}
          <ChevronDown className="h-3.5 w-3.5 text-[#6C6962]" />
        </button>

        {menuOpen && (
          <div className="absolute right-0 top-[calc(100%+8px)] z-40 w-[336px] rounded-2xl border border-[#D2CDC0] bg-white p-2 shadow-[0_20px_50px_rgba(20,20,19,0.16)]">
            <div className="font-mono-num flex items-center justify-between px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#6C6962]">
              <span>Changer de compte</span>
              <span>4 rôles</span>
            </div>

            {(["al", "sm", "staff", "lead"] as AccountRole[]).map((roleKey) => {
              const p = PERSONAS[roleKey];
              const isAct = account === roleKey;
              const badgeCount = roleBadges[roleKey] || 0;

              if (roleKey === "staff") {
                return (
                  <div
                    key={roleKey}
                    className={`my-1 rounded-[11px] px-2.5 py-2 ${
                      isAct
                        ? "bg-[#FFF1EB] shadow-[inset_0_0_0_1px_rgba(250,80,15,0.24)]"
                        : "bg-[#FAF9F5]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-[#059669] text-[10px] font-bold text-white">
                          SP
                        </span>
                        <div>
                          <div className="text-[12.5px] font-semibold text-[#141413]">Specialists</div>
                          <div className="text-[10.5px] text-[#6C6962]">
                            {isAct ? `Actif : ${specialistPerson.name}` : "Choisir un profil (420)"}
                          </div>
                        </div>
                      </div>
                      {badgeCount > 0 && (
                        <span className="font-mono-num rounded-full bg-[#FA500F] px-1.5 py-0.5 text-[10px] font-semibold text-white">
                          {badgeCount}
                        </span>
                      )}
                    </div>

                    <div className="mt-2 space-y-1.5">
                      {pendingSpecialists.length > 0 && (
                        <div>
                          <div className="font-mono-num mb-1 text-[9.5px] font-semibold uppercase tracking-wider text-[#C23B07]">
                            En attente
                          </div>
                          <div className="flex flex-wrap gap-1">
                            {pendingSpecialists.map((sp) => {
                              const activeSp = specialistPerson.id === sp.id && isAct;
                              return (
                                <button
                                  key={sp.id}
                                  type="button"
                                  onClick={() => {
                                    onSelectSpecialist({ id: sp.id, name: sp.name });
                                    onSwitchAccount("staff", "inbox");
                                    setMenuOpen(false);
                                  }}
                                  title={`Option(s) en attente : ${sp.customers.join(", ")}`}
                                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold transition ${
                                    activeSp
                                      ? "border-[#FA500F] bg-[#FA500F] text-white"
                                      : "border-[#FBCBB8] bg-white text-[#C23B07] hover:border-[#FA500F] hover:bg-[#FA500F] hover:text-white"
                                  }`}
                                >
                                  <span className="h-1.5 w-1.5 rounded-full bg-current" />
                                  <span>{sp.name}</span>
                                  <span className="font-mono-num opacity-80">
                                    · {sp.customers[0] || sp.count}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}

                      <div className="flex flex-wrap gap-1">
                        {QUICK_SPECIALISTS.filter(
                          (sp) => !pendingSpecialists.some((ps) => ps.id === sp.id)
                        ).map((sp) => {
                          const activeSp = specialistPerson.id === sp.id && isAct;
                          return (
                            <button
                              key={sp.id}
                              type="button"
                              onClick={() => {
                                onSelectSpecialist({ id: sp.id, name: sp.name });
                                onSwitchAccount("staff", "inbox");
                                setMenuOpen(false);
                              }}
                              className={`rounded-full border px-2 py-0.5 text-[11px] font-medium transition ${
                                activeSp
                                  ? "border-[#059669] bg-[#059669] text-white"
                                  : "border-[#E6E2D8] bg-white text-[#383733] hover:border-[#D2CDC0]"
                              }`}
                            >
                              {sp.short}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                );
              }

              return (
                <button
                  key={roleKey}
                  type="button"
                  onClick={() => {
                    onSwitchAccount(roleKey);
                    setMenuOpen(false);
                  }}
                  className={`flex w-full items-center justify-between gap-2 rounded-[11px] px-2.5 py-2 text-left transition ${
                    isAct
                      ? "bg-[#FFF1EB] shadow-[inset_0_0_0_1px_rgba(250,80,15,0.24)]"
                      : "hover:bg-[#F6F4EE]"
                  }`}
                >
                  <div className="flex items-center gap-2.5">
                    <span
                      className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-[11px] font-bold text-white ${p.avatarBg}`}
                    >
                      {p.initials}
                    </span>
                    <div>
                      <div className="text-[13px] font-semibold text-[#141413]">{p.name}</div>
                      <div className="text-[11px] text-[#6C6962]">
                        {p.title} · {p.sidebarContext}
                      </div>
                    </div>
                  </div>
                  {badgeCount > 0 && (
                    <span className="font-mono-num rounded-full bg-[#FA500F] px-1.5 py-0.5 text-[10px] font-semibold text-white">
                      {badgeCount}
                    </span>
                  )}
                </button>
              );
            })}

            <div className="my-2 h-px bg-[#E6E2D8]" />

            <div className="rounded-[10px] bg-[#F6F4EE] p-2.5">
              <div className="mb-1.5 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
                <span className="inline-flex items-center gap-1">
                  <RotateCcw className={`h-3 w-3 ${resetting ? "animate-spin text-[#FA500F]" : ""}`} />
                  Réinitialiser le jeu de données
                </span>
                <span className="font-mono-num text-[10px] opacity-75">420 profils</span>
              </div>
              <div className="grid grid-cols-3 gap-1.5">
                {(
                  [
                    ["golden_1b", "1B Relais"],
                    ["golden_1a", "1A Nominal"],
                    ["golden_2b", "2B War-Room"],
                  ] as [DemoScenario, string][]
                ).map(([scen, label]) => (
                  <button
                    key={scen}
                    type="button"
                    disabled={resetting}
                    onClick={() => {
                      onResetDemo(scen);
                      setMenuOpen(false);
                    }}
                    className="rounded-lg border border-[#E6E2D8] bg-white px-2 py-1 text-[11px] font-semibold text-[#141413] transition hover:border-[#FA500F] hover:text-[#FA500F] disabled:opacity-50"
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>
    </header>
  );
}
