<template>
  <div>
    <el-alert type="info" class="page-card" :closable="false"
              title="架位是否可用以当前实物占用为准：计划格不占容量，逐件确认实际入位后才占位。长衣需足够净高挂位，折衣按厚度密排，混合区每件各 1 格。">
      <el-button size="small" type="primary" plain style="margin-top: 8px"
                 @click="loadDemo">载入仓储演示（1 长大衣 + 2 薄折衣 + 1 未洗好）</el-button>
    </el-alert>

    <!-- 架位看板 -->
    <el-card class="page-card">
      <template #header>
        架位看板
        <el-button size="small" style="float: right" @click="load">刷新</el-button>
      </template>
      <el-row :gutter="12">
        <el-col :span="8" v-for="z in zones" :key="z.id">
          <el-card shadow="never" class="zone-card">
            <h4>{{ z.name }}（{{ z.zone_type_label }}）</h4>
            <p class="muted">{{ z.note }}</p>
            <div v-for="s in z.slots" :key="s.id" class="slot"
                 :class="{ damaged: s.status === 'DAMAGED' }">
              <div class="slot-head">
                <strong>{{ s.code }}</strong>
                <el-tag size="small" :type="s.status === 'DAMAGED' ? 'danger' : 'success'">
                  {{ s.status === 'DAMAGED' ? '损坏' : '正常' }}
                </el-tag>
              </div>
              <div class="muted">
                <span v-if="s.slot_type === 'HANG'">净高 {{ s.height }} · 每件 1 位</span>
                <span v-else-if="s.slot_type === 'FOLD'">厚度容量 {{ s.capacity }} · 已用 {{ s.used }}</span>
                <span v-else>混合格每件 1 格<template v-if="s.height"> · 净高 {{ s.height }}</template></span>
              </div>
              <div v-if="s.garments.length" class="slot-items">
                <el-tag v-for="g in s.garments" :key="g.id" size="small" class="g-tag" type="info">
                  {{ g.tag }}<span v-if="g.storage_form === 'FOLD'">（厚{{ g.fold_thickness }}）</span>
                </el-tag>
              </div>
              <div class="slot-actions">
                <el-button v-if="s.status === 'OK'" size="small" type="warning"
                           @click="damage(s)">标记损坏</el-button>
                <el-button v-else size="small" type="success" @click="repair(s)">修复</el-button>
              </div>
            </div>
          </el-card>
        </el-col>
      </el-row>
    </el-card>

    <el-row :gutter="16">
      <!-- 存放形态 + 上架建议 -->
      <el-col :span="14">
        <el-card class="page-card">
          <template #header>待上架衣物（质检合格，维护存放形态后生成建议）</template>
          <el-table :data="readyGarments" size="small">
            <el-table-column prop="tag" label="标签" width="110" />
            <el-table-column prop="description" label="描述" width="100" />
            <el-table-column label="形态" width="120">
              <template #default="{ row }">
                <el-tag v-if="row.storage_form === 'HANG'" size="small">悬挂 净高{{ row.required_height }}</el-tag>
                <el-tag v-else-if="row.storage_form === 'FOLD'" size="small" type="warning">折衣 厚{{ row.fold_thickness }}</el-tag>
                <span v-else class="muted">未维护</span>
              </template>
            </el-table-column>
            <el-table-column label="维护形态" min-width="200">
              <template #default="{ row }">
                <el-button size="small" @click="openForm(row, 'HANG')">设为悬挂</el-button>
                <el-button size="small" @click="openForm(row, 'FOLD')">设为折衣</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!readyGarments.length" description="暂无待上架衣物" :image-size="50" />
        </el-card>

        <el-card class="page-card">
          <template #header>上架建议（计划，不占容量）</template>
          <div style="display: flex; gap: 8px; align-items: center">
            <el-select v-model="suggestOrderId" placeholder="选择订单" style="width: 220px">
              <el-option v-for="o in ordersWithReady" :key="o.id" :value="o.id"
                         :label="`${o.code} · 待上架 ${o.readyCount} 件`" />
            </el-select>
            <el-radio-group v-model="strategy">
              <el-radio-button value="MIX_FIRST">混合区优先（少跨区）</el-radio-button>
              <el-radio-button value="FORM_PARTITION">形态分区密排（省空间）</el-radio-button>
            </el-radio-group>
            <el-button type="primary" :disabled="!suggestOrderId" @click="buildSuggestion">生成建议</el-button>
          </div>
          <div v-if="comparison" class="compare">
            <el-tag type="success">混合区：{{ comparison.MIX_FIRST.slots_used }} 格 / {{ comparison.MIX_FIRST.zones_used }} 区</el-tag>
            <el-tag type="warning">形态分区：{{ comparison.FORM_PARTITION.slots_used }} 格 / {{ comparison.FORM_PARTITION.zones_used }} 区</el-tag>
            <el-tag v-if="comparison[strategy].shortage_garment_ids.length" type="danger">
              {{ comparison[strategy].shortage_garment_ids.length }} 件容量不足
            </el-tag>
          </div>
          <el-table :data="suggestions" size="small" style="margin-top: 10px">
            <el-table-column prop="tag" label="标签" width="110" />
            <el-table-column prop="slot_code" label="计划架位" width="110" />
            <el-table-column prop="strategy" label="策略" width="130" />
            <el-table-column prop="status" label="状态" width="100" />
            <el-table-column label="操作" min-width="160">
              <template #default="{ row }">
                <template v-if="row.status === 'PLANNED'">
                  <el-button size="small" type="primary" @click="confirmSug(row)">确认实际入位</el-button>
                  <el-button size="small" @click="cancelSug(row)">取消</el-button>
                </template>
                <span v-else class="muted">已处理</span>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>

      <!-- 换架 / 归架 / 待办 -->
      <el-col :span="10">
        <el-card class="page-card">
          <template #header>换架（两阶段：目的位接收前保留原位）</template>
          <el-form label-width="90px">
            <el-form-item label="衣物标签">
              <el-input v-model="moveTag" placeholder="如 ST-FOLD-1" />
            </el-form-item>
            <el-form-item label="目的架位">
              <el-select v-model="moveSlotId" placeholder="选择架位" style="width: 100%">
                <el-option v-for="s in allSlots" :key="s.id" :value="s.id"
                           :label="`${s.code}（${s.status === 'DAMAGED' ? '损坏' : '剩余 ' + s.remaining}）`" />
              </el-select>
            </el-form-item>
            <el-button type="primary" :disabled="!moveTag || !moveSlotId" @click="startMove">发起换架</el-button>
          </el-form>
          <el-table :data="moves" size="small" style="margin-top: 8px">
            <el-table-column prop="tag" label="标签" width="100" />
            <el-table-column label="路径" min-width="140">
              <template #default="{ row }">{{ row.from_slot }} → {{ row.to_slot }}</template>
            </el-table-column>
            <el-table-column label="操作" width="150">
              <template #default="{ row }">
                <el-button size="small" type="primary" @click="completeMove(row)">目的位接收</el-button>
                <el-button size="small" @click="cancelMove(row)">取消</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card class="page-card">
          <template #header>柜台暂存（取消领取后须店员凭实物归架）</template>
          <el-table :data="counterGarments" size="small">
            <el-table-column prop="tag" label="标签" width="110" />
            <el-table-column label="保管人" width="110">
              <template #default="{ row }">{{ row.position.counter_holder }}</template>
            </el-table-column>
            <el-table-column label="归架" min-width="170">
              <template #default="{ row }">
                <el-select v-model="returnSlot[row.id]" size="small" placeholder="选择架位" style="width: 110px">
                  <el-option v-for="s in allSlots.filter((x) => x.status === 'OK')" :key="s.id"
                             :value="s.id" :label="s.code" />
                </el-select>
                <el-button size="small" type="primary" :disabled="!returnSlot[row.id]"
                           @click="returnShelf(row)">归架</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!counterGarments.length" description="柜台无暂存衣物" :image-size="50" />
        </el-card>

        <el-card class="page-card">
          <template #header>缺件查找待办（{{ todos.length }}）</template>
          <el-table :data="todos" size="small">
            <el-table-column prop="tag" label="标签" width="110" />
            <el-table-column prop="note" label="说明" min-width="160" show-overflow-tooltip />
            <el-table-column label="操作" width="90">
              <template #default="{ row }">
                <el-button size="small" type="success" @click="resolveTodo(row)">已找到</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!todos.length" description="无待办" :image-size="50" />
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="formDialog" :title="`维护存放形态 · ${formRow?.tag}`" width="420px">
      <el-form v-if="formRow">
        <el-form-item v-if="formKind === 'HANG'" label="所需净高">
          <el-input-number v-model="formHeight" :min="1" />
        </el-form-item>
        <el-form-item v-else label="折衣厚度">
          <el-input-number v-model="formThickness" :min="0.1" :step="0.1" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formDialog = false">取消</el-button>
        <el-button type="primary" @click="saveForm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const zones = ref([])
const allOrders = ref([])
const suggestions = ref([])
const moves = ref([])
const todos = ref([])
const suggestOrderId = ref(null)
const strategy = ref('MIX_FIRST')
const comparison = ref(null)
const moveTag = ref('')
const moveSlotId = ref(null)
const returnSlot = reactive({})
const formDialog = ref(false)
const formRow = ref(null)
const formKind = ref('HANG')
const formHeight = ref(140)
const formThickness = ref(0.8)

const allSlots = computed(() => zones.value.flatMap((z) => z.slots))
const readyGarments = computed(() =>
  allOrders.value.flatMap((o) => (o.garments || []).filter((g) => g.status === 'READY_PICKUP' && !g.position))
)
const ordersWithReady = computed(() =>
  allOrders.value
    .map((o) => ({ ...o, readyCount: (o.garments || []).filter((g) => g.status === 'READY_PICKUP' && !g.position).length }))
    .filter((o) => o.readyCount > 0)
)
const counterGarments = computed(() =>
  allOrders.value
    .flatMap((o) => o.garments || [])
    .filter((g) => g.position?.location_type === 'COUNTER')
)

async function loadDemo() {
  try {
    const { data } = await api.post('/demo/storage-scenario')
    ElMessage.success(`已载入演示订单 ${data.order_code}`)
  } catch (e) {
    // 已存在时后端返回 409，错误提示已由拦截器给出
  }
  await load()
}

async function load() {
  const [{ data: z }, { data: os }, { data: sg }, { data: mv }, { data: td }] = await Promise.all([
    api.get('/storage/zones'),
    api.get('/orders'),
    api.get('/storage/suggestions?status=PLANNED'),
    api.get('/storage/moves?status=IN_TRANSIT'),
    api.get('/storage/todos?status=OPEN'),
  ])
  zones.value = z
  const details = await Promise.all(os.map((o) => api.get(`/orders/${o.id}`)))
  allOrders.value = details.map((d) => d.data)
  suggestions.value = sg
  moves.value = mv
  todos.value = td
}

async function damage(s) {
  await api.post(`/storage/slots/${s.id}/damage`)
  ElMessage.warning(`架位 ${s.code} 已损坏，停止入位`)
  await load()
}
async function repair(s) {
  await api.post(`/storage/slots/${s.id}/repair`)
  ElMessage.success(`架位 ${s.code} 已修复`)
  await load()
}

function openForm(row, kind) {
  formRow.value = row
  formKind.value = kind
  formDialog.value = true
}
async function saveForm() {
  const body = formKind.value === 'HANG'
    ? { storage_form: 'HANG', required_height: formHeight.value }
    : { storage_form: 'FOLD', fold_thickness: formThickness.value }
  await api.post(`/storage/garments/${formRow.value.id}/form`, body)
  ElMessage.success('存放形态已保存')
  formDialog.value = false
  await load()
}

async function buildSuggestion() {
  const { data } = await api.post('/storage/suggestions',
    { order_id: suggestOrderId.value, strategy: strategy.value })
  comparison.value = data.comparison
  ElMessage.success('建议已生成（计划，未确认不占容量）')
  await load()
}
async function confirmSug(row) {
  await api.post(`/storage/suggestions/${row.id}/confirm`)
  ElMessage.success(`${row.tag} 已确认实际入位`)
  await load()
}
async function cancelSug(row) {
  await api.post(`/storage/suggestions/${row.id}/cancel`)
  ElMessage.info('建议已取消')
  await load()
}

function findGarment(tag) {
  return allOrders.value.flatMap((o) => o.garments || []).find((g) => g.tag === tag.trim())
}
async function startMove() {
  const g = findGarment(moveTag.value)
  if (!g) return ElMessage.error('未找到该标签衣物')
  const { data } = await api.post('/storage/moves', { garment_id: g.id, to_slot_id: moveSlotId.value })
  ElMessage.success(`换架工单 #${data.id} 已发起，原位保留至目的位接收`)
  moveTag.value = ''
  moveSlotId.value = null
  await load()
}
async function completeMove(row) {
  await api.post(`/storage/moves/${row.id}/complete`)
  ElMessage.success('目的位已实际接收，换架完成')
  await load()
}
async function cancelMove(row) {
  await api.post(`/storage/moves/${row.id}/cancel`)
  ElMessage.info('换架取消，衣物仍在原位')
  await load()
}
async function returnShelf(row) {
  await api.post(`/storage/garments/${row.id}/return-to-shelf`, { slot_id: returnSlot[row.id] })
  ElMessage.success(`${row.tag} 已由店员实物归架`)
  await load()
}
async function resolveTodo(row) {
  await api.post(`/storage/todos/${row.id}/resolve`)
  ElMessage.success('缺件待办已处理')
  await load()
}

onMounted(load)
</script>

<style scoped>
.zone-card { margin-bottom: 12px; }
.slot { border: 1px solid #ebeef5; border-radius: 6px; padding: 8px; margin-bottom: 8px; }
.slot.damaged { border-color: #f56c6c; background: #fef0f0; }
.slot-head { display: flex; justify-content: space-between; align-items: center; }
.slot-items { margin: 6px 0; }
.g-tag { margin: 2px 4px 2px 0; }
.slot-actions { margin-top: 6px; text-align: right; }
.compare { margin-top: 10px; display: flex; gap: 10px; }
</style>
