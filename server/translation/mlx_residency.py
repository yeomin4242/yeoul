"""Bounded residency for the resident translator, including idle intervals."""
from pathlib import Path
GIB=2**30

def worker_environment(name,parent):
    env=dict(parent)
    if name=='qwen':env.setdefault('MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS','1000')
    return env

def configure(mx,minimum=0):
    info=mx.device_info()
    recommended=int(info.get('max_recommended_working_set_size',0))
    total=int(info.get('memory_size',0))
    if recommended<=0 or total<=GIB:return 0
    # MLX-LM restores its previous wired limit after each generation. Keep a
    # model-sized baseline, rather than restoring the default zero at idle.
    # This is a residency allowance, not another allocation or an OS setting.
    active=max(mx.get_active_memory(),minimum);step=GIB//4
    desired=((active+4*GIB+step-1)//step)*step
    limit=min(desired,recommended,total-GIB)
    mx.set_wired_limit(limit)
    return limit

def load_resident(mx,loader,path):
    # Paging in all weights before wiring them doubles cold-start work under
    # pressure. Size the allowance from local checkpoint files before load().
    weight_bytes=sum(p.stat().st_size for p in Path(path).glob('*.safetensors'))
    configure(mx,weight_bytes)
    model,tokenizer=loader(str(path))
    mx.eval(model.parameters())
    return model,tokenizer,configure(mx)
