import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function RunLoading() {
  return (
    <>
      <LoadingNote>Loading the run.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[18px] w-48" />
        <Placeholder className="h-[34px] w-2/5" />
        <Placeholder className="h-[18px] w-3/5" />
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-px rounded-lg border border-rule bg-surface p-px min-[701px]:grid-cols-5" aria-hidden="true">
        {[0, 1, 2, 3, 4].map((step) => (
          <div key={step} className="grid gap-1.5 px-4 py-3">
            <Placeholder className="h-4 w-20" />
            <Placeholder className="h-3 w-14" />
          </div>
        ))}
      </div>
      <div className="grid gap-3 rounded-lg border border-rule bg-surface p-6" aria-hidden="true">
        <Placeholder className="h-6 w-48" />
        <Placeholder className="h-[21px] w-2/5" />
        <Placeholder className="h-9 w-36" />
      </div>
    </>
  );
}
