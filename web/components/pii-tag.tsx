import type { PiiTag as Tag } from "@/lib/inspect-view";

/** DESIGN.md section 4: a purple outline pill with the class name. Purple means personal data only. */
export function PiiTag({ tag }: { tag: Tag }) {
  return (
    <span className="inline-block rounded-full border border-pii px-2.5 text-caption leading-[18px] font-medium whitespace-nowrap text-pii" data-testid="pii-tag">
      {tag.label}
    </span>
  );
}
