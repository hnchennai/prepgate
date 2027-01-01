import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function ProfileLoading() {
  return (
    <>
      <LoadingNote>Loading the profile.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[18px] w-64" />
        <Placeholder className="h-[34px] w-32" />
        <Placeholder className="h-[18px] w-56" />
        <Placeholder className="h-[21px] w-3/5" />
      </div>
      <div className="grid gap-px overflow-hidden rounded-lg border border-rule bg-surface" aria-hidden="true">
        <Placeholder className="h-10 rounded-none" />
        {[0, 1, 2, 3, 4, 5, 6, 7].map((row) => (
          <div key={row} className="flex h-12 items-center gap-6 px-4">
            <Placeholder className="h-3.5 w-36" />
            <Placeholder className="h-3.5 w-16" />
            <Placeholder className="h-3.5 w-20" />
            <Placeholder className="h-3.5 w-14" />
            <Placeholder className="h-3.5 w-14" />
            <Placeholder className="h-3.5 w-16" />
            <Placeholder className="h-3.5 w-28" />
            <Placeholder className="h-3.5 w-24" />
          </div>
        ))}
      </div>
    </>
  );
}
