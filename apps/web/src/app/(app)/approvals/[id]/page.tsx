import { redirect } from "next/navigation";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Notifications and emails link to `/approvals/<id>`. The request itself lives in the drawer
 * on the main screen, so send the browser there with the drawer open.
 */
export default async function ApprovalRequestPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  redirect(UUID.test(id) ? `/approvals?request=${id}` : "/approvals");
}
