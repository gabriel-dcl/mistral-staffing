import { Check } from "lucide-react";
import { OFFER_STEPS, deriveOfferStatus, type OfferBannerTone } from "../../state/offerStatus";
import type { RequestItem } from "../../types";

interface OfferStatusBannerProps {
  request: RequestItem | null;
  roleLabel?: string | null;
  missingFields: string[];
  filledChecks: number;
  totalChecks: number;
  completenessPct: number;
  hasExternalBrief: boolean;
  onQuickApprove?: (planId: string) => void;
  onJumpToApprovals?: () => void;
}

const TONE_STYLES: Record<
  OfferBannerTone,
  { card: string; dot: string; headline: string; bar: string }
> = {
  neutral: {
    card: "border-[#E6E2D8] bg-white",
    dot: "bg-[#8E8A81]",
    headline: "text-[#383733]",
    bar: "#8E8A81",
  },
  active: {
    card: "border-[#DBEAFE] bg-white",
    dot: "bg-[#2563EB]",
    headline: "text-[#1E40AF]",
    bar: "#2563EB",
  },
  action: {
    card: "border-[#FBCBB8] bg-[#FFFDFB]",
    dot: "bg-[#FA500F]",
    headline: "text-[#C23B07]",
    bar: "#FA500F",
  },
  warning: {
    card: "border-[#FDE68A] bg-white",
    dot: "bg-[#D97706]",
    headline: "text-[#92400E]",
    bar: "#FA500F",
  },
  danger: {
    card: "border-[#FECDD3] bg-white",
    dot: "bg-[#E11D48]",
    headline: "text-[#BE123C]",
    bar: "#E11D48",
  },
  success: {
    card: "border-[#A7F3D0] bg-white",
    dot: "bg-[#059669]",
    headline: "text-[#047857]",
    bar: "#059669",
  },
};

export function OfferStatusBanner({
  request,
  roleLabel,
  missingFields,
  filledChecks,
  totalChecks,
  completenessPct,
  hasExternalBrief,
  onQuickApprove,
  onJumpToApprovals,
}: OfferStatusBannerProps) {
  const summary = deriveOfferStatus(request, missingFields, hasExternalBrief);
  const style = TONE_STYLES[summary.tone];

  return (
    <section
      className={`shrink-0 rounded-[15px] border px-4 py-3.5 shadow-[0_1px_2px_rgba(20,20,19,0.03)] ${style.card}`}
    >
      <div className="mb-2.5 flex items-center justify-between gap-2">
        <span className="font-mono-num text-[10px] font-semibold uppercase tracking-[0.08em] text-[#6C6962]">
          Suivi de l&apos;offre{roleLabel ? ` · ${roleLabel}` : ""}
        </span>
        {summary.showCompleteness && (
          <span className="font-mono-num text-[11px] font-semibold text-[#6C6962]">
            {filledChecks}/{totalChecks} · {completenessPct}%
          </span>
        )}
      </div>

      {/* 5-step horizontal pipeline rail */}
      {summary.activeStepIndex >= 0 && (
        <div className="mb-2.5 flex items-center">
          {OFFER_STEPS.map((step, idx) => {
            const isDone = summary.allDone || idx < summary.activeStepIndex;
            const isCurrent = !summary.allDone && idx === summary.activeStepIndex;
            return (
              <div
                key={step.id}
                className={`flex items-center ${idx < OFFER_STEPS.length - 1 ? "flex-1" : ""}`}
              >
                <div className="flex items-center gap-1.5">
                  <span
                    className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[9px] font-bold transition ${
                      isDone
                        ? "bg-[#059669] text-white"
                        : isCurrent
                          ? `${style.dot} text-white ring-2 ring-current/15`
                          : "border border-[#D2CDC0] bg-white text-[#8E8A81]"
                    }`}
                  >
                    {isDone ? <Check className="h-2.5 w-2.5 stroke-[3]" /> : idx + 1}
                  </span>
                  <span
                    className={`whitespace-nowrap text-[11px] ${
                      isCurrent
                        ? `font-semibold ${style.headline}`
                        : isDone
                          ? "font-medium text-[#383733]"
                          : "text-[#8E8A81]"
                    }`}
                  >
                    {step.label}
                  </span>
                </div>
                {idx < OFFER_STEPS.length - 1 && (
                  <div
                    className={`mx-2 h-[1.5px] flex-1 rounded-full ${
                      isDone ? "bg-[#059669]/60" : "bg-[#E2DDD2]"
                    }`}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* 1-line factual recap + contextual action */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex-1 text-[12px] leading-snug">
          <span className={`font-semibold ${style.headline}`}>{summary.headline}</span>
          {summary.detail && (
            <span className="text-[#57544E]"> — {summary.detail}</span>
          )}
        </div>

        {summary.pendingPlanId && onQuickApprove && onJumpToApprovals && (
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => onQuickApprove(summary.pendingPlanId!)}
              className="rounded-lg bg-[#FA500F] px-2.5 py-1 text-[11.5px] font-semibold text-white transition hover:bg-[#D93F06]"
            >
              Approuver
            </button>
            <button
              type="button"
              onClick={onJumpToApprovals}
              className="rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
            >
              Détails
            </button>
          </div>
        )}
      </div>

      {/* Slim completeness progress bar ONLY while qualifying */}
      {summary.showCompleteness && (
        <div className="mt-2.5 h-1 overflow-hidden rounded-full bg-[#EAE6DC]">
          <div
            className="h-full rounded-full transition-all duration-300"
            style={{
              width: `${completenessPct}%`,
              backgroundColor: style.bar,
            }}
          />
        </div>
      )}
    </section>
  );
}
