import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function ReadinessLoading() {
  return (
    <>
      <LoadingNote>Loading readiness.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[18px] w-64" />
        <Placeholder className="h-[34px] w-40" />
        <Placeholder className="h-[18px] w-56" />
        <Placeholder className="h-[21px] w-3/5" />
      </div>
      {[0, 1, 2].map((card) => (
        <div key={card} className="grid gap-5 rounded-lg border border-rule bg-surface p-6" aria-hidden="true">
          <div className="grid gap-1.5">
            <Placeholder className="h-[26px] w-48" />
            <Placeholder className="h-6 w-36" />
            <Placeholder className="h-3.5 w-80" />
          </div>
          <div className="grid gap-2">
            <Placeholder className="h-5 w-20" />
            {[0, 1, 2].map((row) => (
              <Placeholder key={row} className="h-10" />
            ))}
          </div>
          <div className="grid gap-2">
            <Placeholder className="h-5 w-20" />
            <Placeholder className="h-7 w-72" />
            <Placeholder className="h-24" />
          </div>
          <div className="grid gap-2">
            <Placeholder className="h-5 w-52" />
            <Placeholder className="h-3.5 w-2/3" />
            <Placeholder className="h-3.5 w-1/2" />
          </div>
        </div>
      ))}
    </>
  );
}
