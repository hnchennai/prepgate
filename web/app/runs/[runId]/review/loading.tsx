import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function ReviewLoading() {
  return (
    <>
      <LoadingNote>Loading the review.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[18px] w-64" />
        <Placeholder className="h-[34px] w-32" />
        <Placeholder className="h-[18px] w-56" />
        <Placeholder className="h-[21px] w-3/5" />
      </div>
      <div className="grid gap-3" aria-hidden="true">
        <Placeholder className="h-[26px] w-48" />
        {[0, 1, 2, 3].map((row) => (
          <div key={row} className="grid gap-3 rounded-lg border border-rule bg-surface p-4">
            <Placeholder className="h-3.5 w-40" />
            <div className="grid gap-3 min-[701px]:grid-cols-3">
              <Placeholder className="h-9" />
              <Placeholder className="h-9" />
              <Placeholder className="h-9" />
            </div>
            <Placeholder className="h-3.5 w-2/3" />
          </div>
        ))}
      </div>
    </>
  );
}
