import { cn } from "@/lib/utils";

/** A grey block shaped like what it stands for. No spinner, nothing that moves (DESIGN.md section 7). */
export function Placeholder({ className }: { className?: string }) {
  return <div aria-hidden="true" className={cn("rounded-sm bg-placeholder", className)} />;
}

/** Read by a screen reader while the page loads. Nothing on screen. */
export function LoadingNote({ children }: { children: string }) {
  return (
    <p role="status" className="sr-only">
      {children}
    </p>
  );
}
