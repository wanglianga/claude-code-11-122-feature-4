<template>
  <div>
    <el-alert type="info" class="page-card" :closable="false"
              title="顾客发起领取时固定本次件集合；店员按实物位置拣到柜台暂存（门店仍负保管责任），交付确认才释放责任。扫码失败与集合外件不产生任何状态变化；取消领取不会把已搬衣物远程回架。" />
    <el-row :gutter="16">
      <el-col :span="9">
        <el-card class="page-card">
          <template #header>开启领取（固定本次件集合）</template>
          <el-select v-model="orderId" placeholder="选择订单" style="width: 100%" filterable
                     @change="onOrderChange">
            <el-option v-for="o in pickupable" :key="o.id" :value="o.id"
                       :label="`${o.code} · ${o.customer.name}（可取 ${o.readyCount} 件）`" />
          </el-select>
          <el-checkbox-group v-if="selectable.length" v-model="chosenIds" style="margin-top: 10px">
            <div v-for="g in selectable" :key="g.id">
              <el-checkbox :value="g.id">
                {{ g.tag }} · {{ g.description }}
                <el-tag size="small" style="margin-left: 6px">{{ g.position ? g.position.label : '未入位' }}</el-tag>
              </el-checkbox>
            </div>
          </el-checkbox-group>
          <div style="margin-top: 10px">
            <el-button size="small" @click="chooseAll">全选已就绪</el-button>
            <el-button size="small" @click="chosenIds = []">清空（仅选部分）</el-button>
          </div>
          <el-button type="primary" style="margin-top: 10px" :disabled="!orderId || !chosenIds.length"
                     @click="openPickup">
            开启取衣单（固定 {{ chosenIds.length }} 件）
          </el-button>
          <el-divider />
          <p class="muted">顾客可只领其中几件；件集合开启后固定，不随订单状态变化。</p>
        </el-card>

        <el-card class="page-card">
          <template #header>历史取衣单</template>
          <el-table :data="history" size="small" max-height="260" highlight-current-row
                    @current-change="selectHistory">
            <el-table-column prop="id" label="#" width="50" />
            <el-table-column prop="order_code" label="订单" width="110" />
            <el-table-column prop="fixed_count" label="固定件" width="70" />
            <el-table-column prop="status" label="状态" />
          </el-table>
        </el-card>
      </el-col>

      <el-col :span="15">
        <el-card v-if="pickup" class="page-card">
          <template #header>
            取衣单 #{{ pickup.id }} · 订单 {{ pickup.order_code }}
            <el-tag size="small" style="margin-left: 8px"
                    :type="pickup.status === 'CANCELLED' ? 'danger' : pickup.status === 'CLOSED' ? 'info' : 'success'">
              {{ statusLabel(pickup.status) }}
            </el-tag>
          </template>

          <el-table :data="pickup.items" size="small">
            <el-table-column prop="tag" label="标签" width="110" />
            <el-table-column prop="description" label="描述" width="100" />
            <el-table-column label="当前实物位置" width="170">
              <template #default="{ row }">
                <el-tag size="small" :type="stateTag(row.state)">{{ stateLabel(row) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" min-width="120">
              <template #default="{ row }">
                <template v-if="pickup.status === 'OPEN'">
                  <el-button v-if="row.state === 'ON_SHELF'" size="small" type="primary"
                             @click="pickOne(row)">拣到柜台</el-button>
                  <el-button v-if="row.state === 'COUNTER'" size="small" type="success"
                             @click="deliverOne(row)">交付确认</el-button>
                  <el-tag v-if="row.state === 'DELIVERED'" size="small" type="success">已交付</el-tag>
                  <el-tag v-if="row.state === 'NOT_STORED'" size="small" type="danger">未入位/缺件</el-tag>
                </template>
              </template>
            </el-table-column>
          </el-table>

          <div v-if="pickup.status === 'OPEN'" style="margin-top: 12px">
            <el-button type="primary" @click="pickAll">一键拣齐本次件（缺件自动留待办）</el-button>
            <el-button type="success" :disabled="!pickup.counter_items.length" @click="deliverCounter">
              交付柜台全部（{{ pickup.counter_items.length }} 件）
            </el-button>
            <el-button type="danger" plain @click="cancel">顾客取消领取</el-button>
            <el-button style="float: right" @click="close">关闭取衣单</el-button>
          </div>

          <el-divider />
          <h4>扫码交付（校验本次件集合，失败无副作用）</h4>
          <el-input v-model="tag" placeholder="扫描/输入衣物标签后回车" style="width: 320px"
                    :disabled="pickup.status !== 'OPEN'" @keyup.enter="scan" ref="scanInput" />
          <el-button type="primary" style="margin-left: 8px" :disabled="pickup.status !== 'OPEN'"
                     @click="scan">扫码交付</el-button>
          <p class="muted" style="margin-top: 8px">
            已交付 {{ pickup.delivered.length }} 件 · 柜台暂存 {{ pickup.counter_items.length }} 件 ·
            订单仍在店可取 {{ pickup.remaining_ready.length }} 件
          </p>
        </el-card>

        <el-card v-if="orderDetail" class="page-card">
          <template #header>
            订单 {{ orderDetail.code }} 未完成责任（{{ orderDetail.outstanding_count }} 件，仍由门店负责）
          </template>
          <el-table :data="orderDetail.outstanding" size="small">
            <el-table-column prop="tag" label="标签" width="120" />
            <el-table-column prop="location" label="业务位置" width="180" />
            <el-table-column prop="responsibility" label="责任" />
          </el-table>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api'

const orders = ref([])
const orderDetails = ref({})
const orderId = ref(null)
const chosenIds = ref([])
const pickup = ref(null)
const orderDetail = ref(null)
const history = ref([])
const tag = ref('')
const scanInput = ref(null)

const pickupable = computed(() =>
  orders.value
    .map((o) => ({ ...o, readyCount: (orderDetails.value[o.id]?.garments || []).filter((g) => g.status === 'READY_PICKUP').length }))
    .filter((o) => o.status !== 'COMPLETED' && o.readyCount > 0)
)
const selectable = computed(() =>
  ((orderId.value && orderDetails.value[orderId.value]?.garments) || [])
    .filter((g) => g.status === 'READY_PICKUP')
)

function statusLabel(s) {
  return { OPEN: '进行中', CLOSED: '已关闭', CANCELLED: '顾客已取消' }[s] || s
}
function stateLabel(row) {
  if (row.state === 'ON_SHELF') return `架位 ${row.slot_code || ''}`
  if (row.state === 'COUNTER') return `柜台暂存（${row.counter_holder}）`
  if (row.state === 'DELIVERED') return '已交付'
  return row.missing_todo_id ? '缺件查找中' : '未入位'
}
function stateTag(s) {
  return { ON_SHELF: 'info', COUNTER: 'warning', DELIVERED: 'success', NOT_STORED: 'danger' }[s] || 'info'
}

async function load() {
  const { data: os } = await api.get('/orders')
  orders.value = os
  const details = await Promise.all(os.map((o) => api.get(`/orders/${o.id}`)))
  details.forEach(({ data: d }) => (orderDetails.value[d.id] = d))
  if (pickup.value) {
    const { data } = await api.get(`/pickups/${pickup.value.id}`)
    pickup.value = data
    orderDetail.value = orderDetails.value[data.order_id]
    history.value = (await api.get(`/pickups/by-order/${data.order_id}`)).data
  } else if (orderId.value) {
    orderDetail.value = orderDetails.value[orderId.value]
    history.value = (await api.get(`/pickups/by-order/${orderId.value}`)).data
  }
}

function onOrderChange() {
  chosenIds.value = selectable.value.map((g) => g.id)
  orderDetail.value = orderDetails.value[orderId.value]
  api.get(`/pickups/by-order/${orderId.value}`).then(({ data }) => (history.value = data))
}
function chooseAll() {
  chosenIds.value = selectable.value.map((g) => g.id)
}

async function openPickup() {
  const { data } = await api.post('/pickups', { order_id: orderId.value, garment_ids: chosenIds.value })
  pickup.value = data
  ElMessage.success(`取衣单 #${data.id} 已开启，固定 ${data.fixed_count} 件`)
  await load()
}

async function pickOne(row) {
  const { data } = await api.post(`/pickups/${pickup.value.id}/pick`, { garment_id: row.garment_id })
  if (data.result === 'MISSING') ElMessage.warning(`${row.tag} 未在架位找到，已登记缺件查找待办`)
  else ElMessage.success(`${row.tag} 已拣到柜台，保管人 ${data.counter_holder}`)
  await load()
}
async function pickAll() {
  const { data } = await api.post(`/pickups/${pickup.value.id}/pick-all`)
  ElMessage.success(`拣到柜台 ${data.picked.length} 件` + (data.missing.length ? `；缺件 ${data.missing.length} 件已留待办` : ''))
  await load()
}
async function deliverOne(row) {
  await api.post(`/pickups/${pickup.value.id}/deliver`, { garment_id: row.garment_id })
  ElMessage.success(`${row.tag} 交付确认，门店责任释放`)
  await load()
}
async function deliverCounter() {
  await api.post(`/pickups/${pickup.value.id}/deliver-counter`)
  ElMessage.success('柜台衣物已全部交付确认')
  await load()
}
async function scan() {
  if (!tag.value.trim()) return
  try {
    await api.post(`/pickups/${pickup.value.id}/scan`, { tag: tag.value.trim() })
    ElMessage.success(`已交付 ${tag.value.trim()}`)
  } finally {
    tag.value = ''
    scanInput.value?.focus()
    await load()
  }
}
async function cancel() {
  await ElMessageBox.confirm('取消后已拣到柜台的衣物保留在柜台（不远程回架），须店员到仓储页实物归架。确认取消？',
    '顾客取消领取', { type: 'warning' })
  const { data } = await api.post(`/pickups/${pickup.value.id}/cancel`)
  pickup.value = data
  ElMessage.warning('取衣单已取消；柜台衣物保管人不变，缺件待办继续跟踪')
  await load()
}
async function close() {
  await api.post(`/pickups/${pickup.value.id}/close`)
  ElMessage.info('取衣单已关闭；未领走的衣物仍由门店负责')
  await load()
}
async function selectHistory(row) {
  if (!row) return
  const { data } = await api.get(`/pickups/${row.id}`)
  pickup.value = data
  orderId.value = data.order_id
  orderDetail.value = orderDetails.value[data.order_id]
}

onMounted(load)
</script>
