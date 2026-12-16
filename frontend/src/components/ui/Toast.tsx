import { CheckCircle2, AlertCircle } from "lucide-react";

export interface ToastMessage {
  id: number;
  text: string;
  kind?: "ok" | "error";
}

export function Toast({ toast }: { toast: ToastMessage | null }) {
  if (!toast) return null;
  const isErr = toast.kind === "error";
  return (
    <div
      className={`fixed bottom-5 right-6 z-50 flex items-center gap-2 rounded-xl px-4 py-2.5 text-[12.5px] font-medium shadow-xl transition-all ${
        isErr
          ? "border border-rose-300 bg-[#881337] text-white"
          : "bg-[#141413] text-white"
      }`}
    >
      {isErr ? (
        <AlertCircle className="h-4 w-4 text-rose-200" />
      ) : (
        <CheckCircle2 className="h-4 w-4 text-emerald-400" />
      )}
      <span>{toast.text}</span>
    </div>
  );
}
