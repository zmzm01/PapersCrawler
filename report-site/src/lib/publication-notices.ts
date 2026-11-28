import type { PublicReport } from './reports';

export const statusLabels = {
	delayed: '发布延迟', recovering: '恢复处理中', resolved: '已恢复',
} as const;

export interface PublicationNotice {
	reportDate: string;
	status: keyof typeof statusLabels;
	updatedAt: string;
	summary: string;
	cause: string;
	impact: string;
	progress: string;
	relatedReportId?: string;
}

/** Validate public, manually maintained notices before building pages. */
export function parseNotices(input: unknown, reports: readonly PublicReport[]): PublicationNotice[] {
	const fail = (detail: string): never => { throw new Error(`publication-notices.json: ${detail}`); };
	if (!Array.isArray(input)) return fail('expected an array');
	const dates = new Set<string>();
	const validDate = (value: unknown): value is string => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
	return input.map((value: unknown, index) => {
		if (!value || typeof value !== 'object' || Array.isArray(value)) return fail(`record ${index + 1} must be an object`);
		const item = value as Record<string, unknown>;
		if (!validDate(item.reportDate)) return fail(`record ${index + 1}: invalid reportDate`);
		const label = item.reportDate;
		if (dates.has(label)) return fail(`${label}: duplicate reportDate`);
		dates.add(label);
		if (!validDate(item.updatedAt)) return fail(`${label}: invalid updatedAt`);
		if (typeof item.status !== 'string' || !Object.hasOwn(statusLabels, item.status)) return fail(`${label}: invalid status`);
		for (const field of ['summary', 'cause', 'impact', 'progress']) {
			if (typeof item[field] !== 'string' || !(item[field] as string).trim()) return fail(`${label}: ${field} is required`);
		}
		if (item.relatedReportId !== undefined && !reports.some(report => report.id === item.relatedReportId)) return fail(`${label}: relatedReportId must reference an existing public report`);
		return item as unknown as PublicationNotice;
	}).sort((left, right) => right.reportDate.localeCompare(left.reportDate));
}

/** Return a stable link to an announcement in the unified page. */
export function noticeUrl(notice: PublicationNotice): string {
	return `/notices/#notice-${notice.reportDate.replaceAll('-', '')}`;
}

/** Match a notice to its original report, independently of a follow-up link. */
export function originalReport(notice: PublicationNotice, reports: readonly PublicReport[]): PublicReport | undefined {
	return reports.find(report => report.id === `papers-${notice.reportDate.replaceAll('-', '')}`);
}

/** Merge notices and reports without counting a notice as a report. */
export function archiveEntries(reports: readonly PublicReport[], notices: readonly PublicationNotice[]) {
	return [
		...reports.map(report => ({ date: report.publishedAt.slice(0, 10), report, notice: notices.find(notice => originalReport(notice, [report])) })),
		...notices.filter(notice => !originalReport(notice, reports)).map(notice => ({ date: notice.reportDate, report: undefined, notice })),
	].sort((left, right) => right.date.localeCompare(left.date));
}
