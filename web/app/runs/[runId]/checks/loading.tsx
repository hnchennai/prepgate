import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function ChecksLoading() {
  return (
    <>
      <LoadingNote>Loading the checks.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[18px] w-64" />
        <Placeholder className="h-[34px] w-32" />
        <Placeholder className="h-[18px] w-56" />
        <Placeholder className="h-[21px] w-3/5" />
        <Placeholder className="h-[21px] w-2/5" />
      </div>
      <div className="grid gap-3" aria-hidden="true">
        <Placeholder className="h-6 w-52" />
        <div className="grid gap-px overflow-hidden rounded-lg border border-rule bg-surface">
          {[0, 1, 2, 3, 4, 5, 6, 7].map((row) => (
            <div key={row} className="flex h-10 items-center gap-4 px-4">
              <Placeholder className="h-3.5 w-24" />
              <Placeholder className="h-3.5 w-16" />
              <Placeholder className="h-3.5 w-1/3" />
              <Placeholder className="h-3.5 w-32" />
              <Placeholder className="h-3.5 w-14" />
            </div>
          ))}
        </div>
      </div>
    </>
  );
}
