"""Selected public cached translations only; no meeting text/context is retained."""
import asyncio
from dataclasses import dataclass


PUBLIC_TEXT = {
    'English': 'We are ready to begin the meeting. Everyone can speak clearly and share their ideas. The discussion will continue here while we listen to each other and consider the information together.',
    'Korean': '오늘 회의를 시작합니다. 참석자는 편안하게 의견을 나누고 서로의 이야기를 듣습니다. 함께 내용을 살펴보며 대화를 이어갑니다.',
    'Russian': 'Мы готовы начать встречу. Участники могут ясно выражать свои мысли и внимательно слушать друг друга. Мы продолжим обсуждение и вместе рассмотрим информацию.',
    'Vietnamese': 'Chúng tôi sẵn sàng bắt đầu cuộc họp. Mọi người có thể chia sẻ ý kiến và lắng nghe nhau. Chúng tôi tiếp tục thảo luận và cùng xem xét thông tin.',
    'Khmer': 'សួស្តី។ ខ្ញុំរីករាយដែលបានជួបអ្នកនៅទីនេះ។ យើងអាចនិយាយជាមួយគ្នា ហើយស្តាប់គំនិតរបស់គ្នាទៅវិញទៅមក។',
    'Bengali': 'আমরা আলোচনা শুরু করতে প্রস্তুত। সবাই নিজের মতামত জানাতে পারেন এবং একে অপরের কথা শুনতে পারেন। আমরা একসঙ্গে তথ্য নিয়ে আলোচনা করব।',
}


@dataclass(frozen=True)
class PublicTranslationSpec:
    pairs: tuple
    reference: bool = False

    @classmethod
    def capture(cls, pairs, reference=False):
        if type(reference) is not bool or not isinstance(pairs,(list,tuple)) or not 1<=len(pairs)<=8:
            raise ValueError('Invalid public translation specification')
        result=[]
        for pair in pairs:
            if (not isinstance(pair,(list,tuple)) or len(pair)!=2
                    or any(not isinstance(name,str) or name not in PUBLIC_TEXT for name in pair)
                    or pair[0]==pair[1]):
                raise ValueError('Invalid public translation pair')
            if tuple(pair) not in result:result.append(tuple(pair))
        return cls(tuple(result),reference)


class PublicTranslationWarmup:
    def __init__(self,pool):
        self.pool=pool
        self.spec=None
        self._lock=asyncio.Lock()
        self._worker=None
        self._instance=None
        self._pairs=set()

    def _same_worker(self,worker,instance,cancel):
        if cancel.is_set():raise RuntimeError('Public translation preparation cancelled')
        if self.pool.workers.get('qwen')is not worker or getattr(worker,'instance_id',None)!=instance:
            raise RuntimeError('Translator changed during public preparation')
        process=getattr(worker,'process',None)
        if getattr(worker,'broken',False) or process is not None and process.poll()is not None:
            raise RuntimeError('Translator stopped during public preparation')

    async def _prepare(self,spec,cancel,plain_only):
        async with self._lock:
            if cancel.is_set():raise RuntimeError('Public translation preparation cancelled')
            self.spec=spec
            worker=self.pool.workers['qwen'];instance=getattr(worker,'instance_id',None)
            if not isinstance(instance,str) or not instance:raise RuntimeError('Translator identity unavailable')
            self._same_worker(worker,instance,cancel)
            if self._worker is not worker or self._instance!=instance:
                self._worker,self._instance,self._pairs=worker,instance,set()
            result=await asyncio.to_thread(worker.call,{
                'op':'prepare_translation_prefixes','pairs':[list(pair)for pair in spec.pairs],
                **({'reference':True}if spec.reference else{}),**({'warmup_only':True}if plain_only else{})},cancel)
            self._same_worker(worker,instance,cancel)
            if result.get('type')!='result':raise RuntimeError('Translation prefix preparation failed')
            for source,target in spec.pairs:
                self._same_worker(worker,instance,cancel)
                if (source,target)in self._pairs:continue
                # A reference-enabled six-pair preparation can exceed the
                # existing LRU limit. Ensure this exact plain entry still
                # exists immediately before exercising its real cached path.
                prepared=await asyncio.to_thread(worker.call,{
                    'op':'prepare_translation_prefixes','pairs':[[source,target]],'warmup_only':True},cancel)
                self._same_worker(worker,instance,cancel)
                if prepared.get('type')!='result':raise RuntimeError('Plain translation prefix unavailable')
                result=await asyncio.to_thread(worker.call,{
                    'text':PUBLIC_TEXT[source],'language_name':source,'target_language_name':target,
                    'stream':False,'public_warmup':True},cancel)
                self._same_worker(worker,instance,cancel)
                if (result.get('type')!='result' or not isinstance(result.get('text'),str)
                        or not result['text'].strip() or result.get('truncated')
                        or type(result.get('cached_instruction_tokens'))is not int
                        or result['cached_instruction_tokens']<=0):
                    raise RuntimeError('Cached public translation warmup failed')
                self._pairs.add((source,target))

    async def prepare(self,spec,cancel,*,plain_only=False):
        task=asyncio.create_task(self._prepare(spec,cancel,plain_only))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            try:await asyncio.shield(task)
            except Exception:pass
            raise

    async def restore(self,cancel):
        if self.spec is not None:await self.prepare(self.spec,cancel,plain_only=True)
