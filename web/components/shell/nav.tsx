"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/", label: "Runs", section: (p: string) => p === "/" || p.startsWith("/runs/") },
  { href: "/upload", label: "New run", section: (p: string) => p === "/upload" },
];

export function AppNav() {
  const pathname = usePathname();
  return (
    <nav
      aria-label="App"
      className="flex flex-wrap items-center gap-1 border-b border-rule bg-surface p-3 lg:block lg:border-r lg:border-b-0 lg:px-3 lg:py-5"
    >
      <p className="px-3 py-2 text-lead font-semibold lg:pt-0 lg:pb-4">PrepGate</p>
      {LINKS.map(({ href, label, section }) => {
        const exact = pathname === href;
        const inSection = section(pathname);
        return (
          <Link
            key={href}
            href={href}
            aria-current={exact ? "page" : inSection ? "true" : undefined}
            className={cn(
              "block rounded-md px-3 py-2 text-ink no-underline transition-colors duration-150 ease-out hover:bg-paper",
              inSection && "bg-accent-soft font-medium hover:bg-accent-soft",
            )}
          >
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
