"""Single-frame path for TraceFS Qwen3-VL-Embedding-2B in BF16."""
import numpy as np


def vision(torch, get, image, progress):
    F=torch.nn.functional
    H,W=image.height//32,image.width//32
    rows,cols=2*H,2*W
    def linear(x,mod):
        return F.linear(x,get(mod+".weight"),get(mod+".bias"))
    def ln(x,mod):
        return F.layer_norm(x,(x.shape[-1],),get(mod+".weight"),get(mod+".bias"),1e-6)
    def merge(x,name,stack):
        if stack:
            x=x.reshape(-1,4096)
        x=ln(x,name+".norm").reshape(-1,4096)
        return linear(F.gelu(linear(x,name+".linear_fc1")),name+".linear_fc2")
    # Reorder 16x16 patches by their enclosing 2x2 cell. A still has two equal temporal planes.
    a=torch.from_numpy(np.array(image)).float().sub_(127.5).div_(127.5)
    a=a.view(H,2,16,W,2,16,3).permute(0,3,1,4,6,2,5).reshape(-1,3,1,16,16)
    a=a.expand(-1,-1,2,-1,-1).contiguous().to(device="cuda",dtype=torch.bfloat16)
    x=F.conv3d(a,get("patch_embed.proj.weight"),get("patch_embed.proj.bias"),stride=(2,16,16)).reshape(-1,1024)
    grid=torch.arange(rows*cols).view(H,2,W,2).transpose(1,2).flatten()
    yy,xx=grid//cols,grid%cols
    def points(size,pos):
        coord=torch.linspace(0,47,size)[pos]
        left=coord.long()
        mix=coord-left
        return ((left,1-mix),((left+1).clamp_max(47),mix))
    table=get("pos_embed.weight")
    offsets=[]
    for iy,wy in points(rows,yy):
        for ix,wx in points(cols,xx):
            weight=(wy*wx).to(table).view(-1,1)
            offsets.append(table[(iy*48+ix).to("cuda")]*weight)
    x=x+sum(offsets)
    inv=(10000.0**(torch.arange(0,32,2,dtype=torch.float32)/32)).reciprocal()
    angle=(torch.stack((yy,xx),dim=1).float()[:,:,None]*inv).flatten(1).repeat(1,2).to("cuda")[:,None,:]
    c,s=angle.cos(),angle.sin()
    def rot(a):
        raw=a.float()
        left,right=raw.chunk(2,-1)
        return (c*raw+s*torch.cat((-right,left),dim=-1)).to(a.dtype)
    side=[]
    for layer in range(24):
        block=f"blocks.{layer}."
        h=ln(x,block+"norm1")
        q,k,v=linear(h,block+"attn.qkv").view(-1,3,16,64).unbind(1)
        def heads(z):return z.transpose(0,1).unsqueeze(0)
        output=F.scaled_dot_product_attention(heads(rot(q)),heads(rot(k)),heads(v))
        x=x+linear(output.transpose(1,2).reshape(-1,1024),block+"attn.proj")
        h=linear(ln(x,block+"norm2"),block+"mlp.linear_fc1")
        x=x+linear(F.gelu(h,approximate="tanh"),block+"mlp.linear_fc2")
        if layer in (5,11,17):
            side.append(merge(x,f"deepstack_merger_list.{len(side)}",True))
    final=merge(x,"merger",False)
    progress("visual tokens")
    return final,side
