import type { Metadata } from "next";
import { Suspense } from "react";
import "./globals.css";
import { Sidebar, SidebarSkeleton } from "@/components/sidebar";

export const metadata: Metadata = {
  title: { default: "Recovery Ops Console", template: "%s · Recovery Ops" },
  description: "Ops console for failed-payment recovery cases",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full">
      <body className="flex min-h-full">
        <Suspense fallback={<SidebarSkeleton />}>
          <Sidebar />
        </Suspense>
        <main className="min-w-0 flex-1 px-8 py-6">{children}</main>
      </body>
    </html>
  );
}
