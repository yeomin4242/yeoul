"""Keep a bounded translator residency baseline across generator cleanup."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from server.translation import mlx_residency
from server.translation.mlx_residency import configure,worker_environment
G=2**30
class ResidencyTests(unittest.TestCase):
 def runtime(self,active=14*G,recommended=100*G,total=128*G):
  class Runtime:
   calls=[]
   def get_active_memory(self):return active
   def device_info(self):return {'max_recommended_working_set_size':recommended,'memory_size':total}
   def set_wired_limit(self,value):self.calls.append(value);return 0
  return Runtime()
 def test_budget_tracks_the_loaded_model_and_bounded_cache_headroom(self):
  mx=self.runtime();self.assertEqual(configure(mx),18*G);self.assertEqual(mx.calls,[18*G])
 def test_system_limit_and_other_memory_are_respected(self):
  mx=self.runtime(active=10*G,recommended=12*G,total=16*G);self.assertEqual(configure(mx),12*G)
  mx=self.runtime(active=10*G,recommended=16*G,total=12*G);self.assertLess(configure(mx),12*G)
 def test_refresh_is_translator_only_and_preserves_explicit_environment(self):
  base={'EXAMPLE':'unchanged'}
  self.assertEqual(worker_environment('qwen',base)['MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS'],'1000')
  self.assertNotIn('MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS',worker_environment('qwen_asr',base))
  self.assertEqual(worker_environment('qwen',{'MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS':'0'})['MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS'],'0')
  self.assertEqual(base,{'EXAMPLE':'unchanged'})
 def test_weight_pages_are_resident_during_loading_not_just_after_it(self):
  mx=self.runtime(active=0)
  model=SimpleNamespace(parameters=lambda:[]);mx.eval=lambda _:None
  def loader(path):
   self.assertGreaterEqual(mx.calls[-1],14*G,'Weights were paged in before residency was configured')
   return model,'tokenizer'
  file=SimpleNamespace(stat=lambda:SimpleNamespace(st_size=14*G))
  with patch('pathlib.Path.glob',return_value=[file]):
   loaded=mlx_residency.load_resident(mx,loader,'local-model')
  self.assertIs(loaded[0],model)
