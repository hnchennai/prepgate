import { LoadingNote, Placeholder } from "@/components/placeholder";

export default function UploadLoading() {
  return (
    <>
      <LoadingNote>Loading the upload form.</LoadingNote>
      <div className="grid gap-1.5" aria-hidden="true">
        <Placeholder className="h-[34px] w-40" />
        <Placeholder className="h-[21px] w-96 max-w-full" />
      </div>
      <div className="grid max-w-[720px] gap-6 rounded-lg border border-rule bg-surface p-6" aria-hidden="true">
        {[0, 1, 2, 3, 4, 5].map((field) => (
          <div key={field} className="grid gap-1.5">
            <Placeholder className="h-4 w-28" />
            <Placeholder className="h-9 w-full" />
          </div>
        ))}
        <Placeholder className="h-9 w-40" />
      </div>
    </>
  );
}
