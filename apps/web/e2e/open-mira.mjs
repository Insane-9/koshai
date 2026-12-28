/** Open the chat the way a person does: Mira's diamond, then "Type". */
export async function openMira(page) {
  const type = page.getByRole("button", { name: "Type", exact: true });
  await page.getByRole("button", { name: "Talk to Mira" }).click();
  // Once per device her panel opens by itself to explain "Hey Mira"; a press at that very moment closes it again.
  await type.waitFor({ timeout: 1500 }).catch(() => page.getByRole("button", { name: "Talk to Mira" }).click());
  await type.click();
}
