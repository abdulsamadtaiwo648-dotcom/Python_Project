// Shapes returned by the FastAPI backend.

export interface DashboardSummary {
  username: string;
  today: string;
  current_month: string;
  /** The month the figures are for, 'YYYY-MM'. */
  selected_month: string;
  /** Months with a sale, expense or money in, newest first (never after this month). */
  months_with_data: string[];
  /** Set when this month was empty and an earlier month is shown instead. */
  notice: { current_month: string; shown_month: string; message: string } | null;
  /** Cash for the month shown. Money in is cash but not a sale, so it is not in profit. */
  cash?: CashSummary;
  /** Each active account other than the default, at the end of the month shown. */
  account_balances?: { id: number; name: string; as_of: string; balance: number; balance_text: string }[];
  total_sales: number;
  total_expenses: number;
  net_profit: number;
  total_outstanding: number;
  outstanding_sale_count: number;
  month_income: number;
  month_expenses: number;
  month_net: number;
  income_note: string;
  expense_note: string;
  net_note: string;
  today_collected: number;
  today_expenses: number;
  today_net: number;
  low_stock_items: { item_name: string; stock: number; threshold: number }[];
}

export interface CashSummary {
  month: string;
  sales_collected: number;
  money_in: number;
  expenses: number;
  /** Sales collected minus expenses. */
  profit: number;
  /** Sales collected plus money in minus expenses. */
  cash_balance: number;
  /** Sales payments received in the month, by payment date. */
  payments_received?: number;
  /** Sales payments received + money in (not transfers) - expenses. */
  net_cash_movement?: number;
}

/** Money in that is not a sale (owner capital, loans, refunds, other). */
export interface AccountView {
  id: number;
  name: string;
  is_default: boolean;
  archived: boolean;
  opening_balance: string;
  opening_date: string;
}

export interface MoneyInItem {
  id: number;
  account_id?: number | null;
  amount: number;
  kind: string;
  description: string | null;
  date: string;
  entry_date: string;
}

export interface Sale {
  id: number;
  entry_date?: string;
  description: string;
  total_value: number;
  amount_paid: number;
  balance_owed: number;
  customer_name: string;
  payment_mode: string;
  date: string;
  receipt_id: string;
  checkout_id: string | null;
  checkout_line_id: string | null;
  inventory_item_id: number | null;
  quantity: number;
  unit_price: number;
  sale_type: "unit" | "bulk";
  bundle_count: number | null;
  bundle_size: number | null;
  /** True while the sale is saved on this device but not yet on the server. */
  pending?: boolean;
}

export interface Expense {
  server_id: number;
  amount: number;
  category: string;
  description: string;
  date: string;
  entry_date?: string;
  account_id?: number | null;
  synced: boolean;
}

export interface Product {
  id: number;
  item_name: string;
  price: number;
  stock: number;
  track_stock: boolean;
  low_stock_threshold: number;
  bulk_quantity: number | null;
  bulk_price: number | null;
  image_url?: string | null;
}

export interface BusinessProfile {
  id?: number;
  company_name: string;
  business_phone: string;
  business_address: string;
  instagram_handle: string;
  whatsapp_number: string;
  store_policy: string;
  brand_color: string;
  logo_url: string;
  store_slug: string;
  rc_number?: string;
  business_id?: string;
  profile_updated_at: string;
  profile_change_reason: string;
  profile_change_note: string;
}

export interface CheckoutLine {
  inventory_item_id: number | null;
  quantity: number;
  unit_price?: number;
  item_name?: string;
  sale_type?: "unit" | "bulk";
  checkout_line_id?: string;
}

export type FeatureKey = "offline" | "website" | "reports" | "alerts" | "branding";

export interface PlanInfo {
  key: "free" | "basic" | "pro";
  name: string;
  price: number;
  tagline: string;
  max_products: number | null;
  history_days: number | null;
  features: Record<FeatureKey, boolean>;
}

export interface CurrentPlan {
  plan: "free" | "basic" | "pro";
  plan_name: string;
  state: "trial" | "active" | "grace" | "free";
  ends_at: string | null;
  days_left: number | null;
  cancel_at_period_end: boolean;
  paid_plan: "basic" | "pro" | null;
  period_end: string | null;
  trial_ends_at: string | null;
  trial_used: boolean;
  features: FeatureKey[];
  max_products: number | null;
  history_days: number | null;
  /** Complimentary Pro: a grant from SoloBiz staff, active until complimentary_until. */
  complimentary?: boolean;
  complimentary_until?: string | null;
  complimentary_days_left?: number | null;
  complimentary_reminder?: boolean;
}

export interface Subscription {
  current: CurrentPlan;
  plans: PlanInfo[];
  feature_labels: Record<FeatureKey, string>;
  trial_days: number;
  grace_days: number;
  payments_ready: boolean;
  payments: { plan: string; amount: number; currency: string; status: string; created_at: string }[];
}
