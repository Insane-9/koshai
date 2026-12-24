/** Reference lists for forms. Codes follow ISO 3166-2:IN. */
export const STATES: { code: string; name: string }[] = [
  ["AN", "Andaman and Nicobar Islands"], ["AP", "Andhra Pradesh"], ["AR", "Arunachal Pradesh"], ["AS", "Assam"], ["BR", "Bihar"],
  ["CH", "Chandigarh"], ["CT", "Chhattisgarh"], ["DH", "Dadra and Nagar Haveli and Daman and Diu"], ["DL", "Delhi"], ["GA", "Goa"],
  ["GJ", "Gujarat"], ["HR", "Haryana"], ["HP", "Himachal Pradesh"], ["JK", "Jammu and Kashmir"], ["JH", "Jharkhand"], ["KA", "Karnataka"],
  ["KL", "Kerala"], ["LA", "Ladakh"], ["LD", "Lakshadweep"], ["MP", "Madhya Pradesh"], ["MH", "Maharashtra"], ["MN", "Manipur"],
  ["ML", "Meghalaya"], ["MZ", "Mizoram"], ["NL", "Nagaland"], ["OR", "Odisha"], ["PY", "Puducherry"], ["PB", "Punjab"], ["RJ", "Rajasthan"],
  ["SK", "Sikkim"], ["TN", "Tamil Nadu"], ["TG", "Telangana"], ["TR", "Tripura"], ["UP", "Uttar Pradesh"], ["UT", "Uttarakhand"], ["WB", "West Bengal"],
].map(([code, name]) => ({ code: code!, name: name! }));

export const ENTITY_TYPES: { value: string; label: string; hint: string }[] = [
  { value: "pvt_ltd", label: "Private Limited", hint: "Most funded startups" },
  { value: "llp", label: "LLP", hint: "Limited Liability Partnership" },
  { value: "opc", label: "One Person Company", hint: "Single-founder company" },
  { value: "sole_prop", label: "Sole Proprietorship", hint: "You are the business" },
  { value: "partnership", label: "Partnership firm", hint: "" },
  { value: "public_ltd", label: "Public Limited", hint: "" },
  { value: "huf", label: "HUF", hint: "" },
  { value: "trust", label: "Trust / Section 8", hint: "" },
  { value: "other", label: "Other", hint: "" },
];

export function stateName(code: string | null | undefined): string {
  return STATES.find((s) => s.code === code)?.name ?? code ?? "—";
}
