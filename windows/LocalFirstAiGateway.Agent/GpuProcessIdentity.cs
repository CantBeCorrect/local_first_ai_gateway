// Pure classifier, shared with the Linux regression suite. PID/name alone is never
// sufficient: the SCM service PID, image paths and creation ordering must agree.
internal enum GpuProcessKind { Managed, External, Unidentified }
internal sealed record GpuProcessIdentity(int Pid,int ParentPid,string? Image,long? Created);
internal static class GpuProcessClassifier {
    internal static GpuProcessKind Classify(int pid,int servicePid,string? supervisorImage,string? ollamaImage,string? runnerImage,
        IReadOnlyDictionary<int,GpuProcessIdentity> processes,long windowStart,
        int agentServicePid=0,string? agentSupervisorImage=null,string? audioTseImage=null) {
        static bool Same(string? a,string? b)=>a is not null && b is not null && string.Equals(a,b,StringComparison.OrdinalIgnoreCase);
        if(!processes.TryGetValue(pid,out var leaf) || leaf.Image is null || leaf.Created is not long born || born<=0) return GpuProcessKind.Unidentified;
        // Stage 4 DirectML AudioTse sidecar: managed only when directly parented by the
        // SCM-verified LocalFirstAiGatewayAgent service with matching image path and creation order.
        if(audioTseImage is not null && Same(leaf.Image,audioTseImage)) {
            if(agentServicePid<=0 || agentSupervisorImage is null || !processes.TryGetValue(agentServicePid,out var agentSvc) ||
                !Same(agentSvc.Image,agentSupervisorImage) || agentSvc.Created is not long agentBorn || agentBorn<=0)
                return GpuProcessKind.Unidentified;
            if(born>windowStart) return GpuProcessKind.Unidentified;
            return leaf.ParentPid==agentServicePid && agentBorn<born ? GpuProcessKind.Managed : GpuProcessKind.External;
        }
        if(ollamaImage is null) return GpuProcessKind.Unidentified;
        if(!Same(leaf.Image,ollamaImage) && !Same(leaf.Image,runnerImage)) return GpuProcessKind.External;
        if(servicePid<=0 || supervisorImage is null || ollamaImage is null || !processes.TryGetValue(servicePid,out var service) ||
            !Same(service.Image,supervisorImage) || service.Created is not long serviceBorn || serviceBorn<=0) return GpuProcessKind.Unidentified;
        // A newly created/reused PID cannot be attributed over the entire PDH
        // interval. The next fresh sample can establish its identity.
        if(born>windowStart) return GpuProcessKind.Unidentified;
        var child=leaf; bool seenServer=Same(child.Image,ollamaImage);
        for(int depth=0;depth<8;depth++) {
            if(child.ParentPid==child.Pid || !processes.TryGetValue(child.ParentPid,out var parent) || parent.Created is not long parentBorn ||
                child.Created is not long childBorn || parentBorn<=0 || parentBorn>=childBorn || parent.Image is null) return GpuProcessKind.Unidentified;
            if(parent.Pid==servicePid) return seenServer && Same(child.Image,ollamaImage) && parentBorn==serviceBorn?GpuProcessKind.Managed:GpuProcessKind.External;
            if(!Same(parent.Image,ollamaImage) && !Same(parent.Image,runnerImage)) return GpuProcessKind.External;
            seenServer|=Same(parent.Image,ollamaImage); child=parent;
        }
        return GpuProcessKind.Unidentified;
    }
}
