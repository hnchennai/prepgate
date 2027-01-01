import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function RunsLoading() {
  return (
    <>
      <LoadingNote>Loading runs.</LoadingNote>
      <Placeholder className="h-[34px] w-40" />
      <div className="grid gap-px overflow-hidden rounded-lg border border-rule bg-surface" aria-hidden="true">
        <Placeholder className="h-10 rounded-none" />
        {[0, 1, 2, 3, 4].map((row) => (
          <div key={row} className="flex h-10 items-center gap-6 px-4">
            <Placeholder className="h-3.5 w-1/4" />
            <Placeholder className="h-3.5 w-20" />
            <Placeholder className="h-3.5 w-36" />
            <Placeholder className="h-3.5 w-28" />
          </div>
        ))}
      </div>
    </>
  );
}
