import { fetchApi } from '../utils/api';

export const complaintService = {
  classifyPreview: async ({ title = '', raw_text, latitude = 13.0827, longitude = 80.2707, language = 'en' }) => {
    return await fetchApi('/complaints/classify', {
      method: 'POST',
      body: JSON.stringify({ title, raw_text, latitude, longitude, language }),
    });
  },

  submitComplaint: async (formData) => {
    return await fetchApi('/complaints', {
      method: 'POST',
      body: formData,
      timeoutMs: 120000,
    });
  },

  getComplaint: async (reportId) => {
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}`, {
      method: 'GET',
    });
  },

  listComplaints: async (filters = {}) => {
    const params = new URLSearchParams();
    if (filters.status) params.append('status', filters.status);
    if (filters.department) params.append('department', filters.department);
    if (filters.priority_class) params.append('priority_class', filters.priority_class);
    if (filters.user_id) params.append('user_id', filters.user_id);
    if (filters.limit) params.append('limit', filters.limit);
    if (filters.skip) params.append('skip', filters.skip);

    const qs = params.toString();
    return await fetchApi(`/complaints${qs ? `?${qs}` : ''}`, {
      method: 'GET',
    });
  },

  getStats: async (filters = {}) => {
    const params = new URLSearchParams();
    if (filters.user_id) params.append('user_id', filters.user_id);
    const qs = params.toString();
    return await fetchApi(`/stats${qs ? `?${qs}` : ''}`, {
      method: 'GET',
    });
  },

  upvoteComplaint: async (reportId) => {
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}/upvote`, {
      method: 'POST',
    });
  },

  updateStatus: async (reportId, payload) => {
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}/status`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },

  adminOverride: async (reportId, payload) => {
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}/override`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },

  resolveComplaint: async (reportId, { resolution_remarks = '', resolution_photo = null } = {}) => {
    const formData = new FormData();
    if (resolution_remarks) formData.append('resolution_remarks', resolution_remarks);
    if (resolution_photo) formData.append('resolution_photo', resolution_photo);
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}/resolve`, {
      method: 'PATCH',
      body: formData,
    });
  },

  submitFeedback: async (reportId, payload) => {
    return await fetchApi(`/complaints/${encodeURIComponent(reportId)}/feedback`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },
};
