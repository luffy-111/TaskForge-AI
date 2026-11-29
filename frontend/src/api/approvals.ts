import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  ApprovalDecisionOut,
  ApprovalDecisionRequest,
  ApprovalDetail,
  ApprovalListItem,
  ApprovalStatus,
  PageData,
} from '@/types/api'

export const approvalApi = {
  list(
    status: ApprovalStatus = 'pending',
    page = 1,
    pageSize = 20,
  ): Promise<PageData<ApprovalListItem>> {
    return unwrap<PageData<ApprovalListItem>>(
      http.get<ApiEnvelope<PageData<ApprovalListItem>>>('/approvals', {
        params: { status, page, page_size: pageSize },
        silent: true,
      }),
    )
  },

  get(id: string): Promise<ApprovalDetail> {
    return unwrap<ApprovalDetail>(
      http.get<ApiEnvelope<ApprovalDetail>>(`/approvals/${id}`, { silent: true }),
    )
  },

  decide(
    id: string,
    decision: 'approve' | 'reject',
    payload: ApprovalDecisionRequest = {},
  ): Promise<ApprovalDecisionOut> {
    return unwrap<ApprovalDecisionOut>(
      http.post<ApiEnvelope<ApprovalDecisionOut>>(`/approvals/${id}/${decision}`, payload, {
        silent: true,
      }),
    )
  },
}
