import type { ApplyChangeResponse } from "../types";

export function cutoverOutcome({ applied, evaluated }: ApplyChangeResponse) {
  const warning = (label: string, message: string) =>
    ({ label, message, kind: "error", success: false } as const);
  if (applied?.status === "blocked") {
    return warning("Changement bloqué", "Capacité insuffisante pour augmenter la charge. Aucune modification appliquée.");
  }
  if (applied?.status === "partial") {
    return warning("Changement partiellement appliqué", "La hausse de charge est bloquée. Les autres modifications ont été appliquées.");
  }
  if (applied?.applied) {
    return { label: "✓ Changement appliqué", message: "Changement de plan appliqué.", kind: "ok", success: true } as const;
  }
  if (evaluated.overall_status === "needs_info" || evaluated.clarification_question) {
    return warning("Clarification requise", "Clarification requise avant d'appliquer le changement.");
  }
  return { label: "Aucune modification", message: "Analyse terminée sans modification.", kind: "ok", success: false } as const;
}
