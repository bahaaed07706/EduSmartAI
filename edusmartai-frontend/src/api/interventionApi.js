import axiosClient from "./axiosClient";

const interventionApi = {
    getInterventions: async (params = {}) => {
        const response = await axiosClient.get("/interventions", { params });
        return response.data;
    },

    getInterventionById: async (interventionId) => {
        const response = await axiosClient.get(`/interventions/${interventionId}`);
        return response.data;
    },

    createIntervention: async (data) => {
        const response = await axiosClient.post("/interventions", data);
        return response.data;
    },

    updateIntervention: async (interventionId, data) => {
        const response = await axiosClient.patch(`/interventions/${interventionId}`, data);
        return response.data;
    },

    closeIntervention: async (interventionId, data) => {
        const response = await axiosClient.post(`/interventions/${interventionId}/close`, data);
        return response.data;
    },
};

export default interventionApi;
