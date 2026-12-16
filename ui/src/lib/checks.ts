// What each validation check means and what to do about it, shared by the validation tab and the entry page.
import { N } from "./i18n";

export const CHECK: Record<string, [string, string]> = {
  unbalanced_entries: [N("Entries that do not balance"), N("Debits and credits of the entry differ.")],
  single_line_entries: [N("Single-line entries"), N("An entry with one line cannot balance; the other side is missing.")],
  no_account: [N("Lines without an account"), N("The line names no account, so it counts nowhere.")],
  no_date: [N("Lines without a usable date"), N("The line has no date, so it belongs to no month.")],
  future_date: [N("Lines dated in the future"), N("Dated after today.")],
  debit_and_credit: [N("Lines with both a debit and a credit"), N("A line carries an amount on both sides.")],
  zero_lines: [N("Zero lines"), N("Neither a debit nor a credit.")],
  suspense_balances: [N("Balances on suspense or clearing accounts"), N("Money parked on an account that should be cleared before the close.")],
  unconfirmed_roles: [N("Accounts whose role is still a suggestion"), N("Confirm them under Financial analysis → Account roles; until then the figures are unverified.")],
  unexpected_balance_sign: [N("Balances on the wrong side"), N("A bank or receivables account in credit, or a payables account in debit.")],
  contra_postings: [N("Postings on the unusual side"), N("A debit on an income account or a credit on a cost account: a reversal, a credit note or a mistake.")],
};
export const LEVEL: Record<string, string> = { high: N("Fix before relying on the figures"), medium: N("Check"), low: N("Note") };

