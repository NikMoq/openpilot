/* Exact-stable extension only. Original code/data and DF/F3 are not replaced. */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct __attribute__((packed,aligned(4))) {
  uint8_t fd:1,bus:3,data_len_code:4;
  uint32_t rejected:1,returned:1,extended:1,addr:29;
  uint8_t checksum,data[8];
} CANPacket_t;
_Static_assert(sizeof(CANPacket_t)==16,"original packet ABI");
_Static_assert(offsetof(CANPacket_t,checksum)==5,"original checksum ABI");
_Static_assert(offsetof(CANPacket_t,data)==6,"original data ABI");
#define GRA_EXTERNAL_PACKET
#define CANPACKET_HEAD_SIZE 6U
#define GET_LEN(p) ((p)->data_len_code)
static void *ext_memset(void *dst,int value,size_t len) {uint8_t *p=dst;while(len--)*p++=(uint8_t)value;return dst;}
static void *ext_memcpy(void *dst,const void *src,size_t len) {uint8_t *d=dst;const uint8_t *s=src;while(len--)*d++=*s++;return dst;}
#define memset ext_memset
#define memcpy ext_memcpy
#include "gra_transform.h"
#include "gra_transform.c"

#define BYTE(a) (*(volatile uint8_t *)(uintptr_t)(a))
#define HALF(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define WORD(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define ORIG_MODE 0x20004D20U
#define ORIG_PARAM 0x20004D26U
#define ORIG_CONTROLS 0x20004130U
#define ORIG_MOVING 0x20004135U
#define ORIG_BRAKE 0x2000413DU
#define ORIG_GAS 0x2000413FU
#define ORIG_BRAKE_PREV 0x20004D0CU
#define ORIG_GAS_PREV 0x20004CECU
#define ORIG_RELAY 0x20004D18U
#define ORIG_RX_INVALID 0x20004D24U
#define ORIG_HEARTBEAT_LOST 0x20004EB0U
#define ORIG_CRITICAL_DEPTH 0x20004278U
#define ORIG_TX_BLOCKED 0x20004EA0U
#define ORIG_TX_QUEUES 0x20002134U
#define ORIG_GRA_CHECK 0x2000278CU
#define MICROSECONDS WORD(0x40000024U)

typedef void (*original_send_fn)(CANPacket_t *,uint8_t,bool);
typedef void (*original_checksum_fn)(CANPacket_t *);
static void original_send(CANPacket_t *p,uint8_t bus,bool skip) {((original_send_fn)(uintptr_t)0x0800AC41U)(p,bus,skip);}
static void original_checksum(CANPacket_t *p) {((original_checksum_fn)(uintptr_t)0x0800A6E5U)(p);}

typedef struct {uint32_t primask;uint8_t depth;} lock_state;
static lock_state lock_enter(void) {
  lock_state saved;
  __asm__ volatile("mrs %0, primask\ncpsid i":"=r"(saved.primask)::"memory");
  saved.depth=BYTE(ORIG_CRITICAL_DEPTH);
  BYTE(ORIG_CRITICAL_DEPTH)=(uint8_t)(saved.depth+1U);
  return saved;
}
static void lock_exit(lock_state saved) {
  BYTE(ORIG_CRITICAL_DEPTH)=saved.depth;
  __asm__ volatile("dmb\nmsr primask, %0"::"r"(saved.primask):"memory");
}

enum {IDLE,ACCEPTED,WAIT_RELEASE,COMPLETE,REJECTED,ABORTED_PENDING_RELEASE,ABORTED,ABORTED_NO_PRESS};
typedef struct __attribute__((packed)) {uint8_t version,state,button,reason;uint16_t request_id,tx_counter;} status_t;
typedef struct {
  gra_state core;
  status_t status;
  CANPacket_t expected_release;
  uint32_t native_us,native_raw;
  uint8_t native_counter;
  bool initialized,have_native,stream_seen,wait_return,awv_active;
  bool radar_seen,radar_was_active,rearm_pressing,rearm_waiting;
  uint8_t radar_status,engine_cruise,rearm_tries;
  uint32_t radar_us,rearm_us,lead_us;
  bool lead_fresh;
  uint32_t stand_us;
  bool stand_brake;
} extension_state;
static extension_state extension;
_Static_assert(sizeof(extension_state)<=1024,"extension state budget");

static bool mode_valid(void) {return HALF(ORIG_MODE)==21U && HALF(ORIG_PARAM)==0U;}
static bool original_guards(void) {
  return mode_valid() && BYTE(ORIG_CONTROLS) && !BYTE(ORIG_BRAKE) && !BYTE(ORIG_BRAKE_PREV) &&
    !BYTE(ORIG_GAS) && !BYTE(ORIG_GAS_PREV) && !BYTE(ORIG_RELAY) &&
    !BYTE(ORIG_RX_INVALID) && !BYTE(ORIG_HEARTBEAT_LOST);
}
static bool original_native_status_valid(uint32_t now,uint8_t previous_counter) {
  /* Original status is observed only. No speculative original RX call and
   * no original counter/status writes occur. A mode reset clears seen/CRC. */
  uint32_t elapsed=now-WORD(ORIG_GRA_CHECK+80U);
  return BYTE(ORIG_GRA_CHECK+60U) && WORD(ORIG_GRA_CHECK+64U)==0U &&
    BYTE(ORIG_GRA_CHECK+68U) && WORD(ORIG_GRA_CHECK+72U)==0U &&
    BYTE(ORIG_GRA_CHECK+77U)==previous_counter && !BYTE(ORIG_GRA_CHECK+84U) &&
    elapsed<=60000U;
}
static void stop_transaction(uint8_t reason) {
  bool outstanding=extension.core.pressed_outstanding || extension.core.release_required || extension.wait_return;
  gra_reset(&extension.core);
  extension.have_native=false;
  if(extension.status.state==ACCEPTED || extension.status.state==WAIT_RELEASE) {
    extension.status.state=outstanding?ABORTED_PENDING_RELEASE:ABORTED_NO_PRESS;
    extension.status.reason=reason;
  }
}
static void refresh(uint32_t now) {
  if(!original_guards() || (extension.have_native && now-extension.native_us>60000U)) {
    stop_transaction(GRA_GUARD);return;
  }
  gra_tick(&extension.core,now);
  if(extension.status.state==ACCEPTED && !extension.core.active && extension.core.reason==GRA_TIMEOUT) {
    extension.status.state=(extension.core.pressed_outstanding||extension.core.release_required||extension.wait_return)?ABORTED_PENDING_RELEASE:ABORTED_NO_PRESS;
    extension.status.reason=GRA_TIMEOUT;
  }
}

void exact_icbm_init(void) {
  ext_memset(&extension,0,sizeof(extension));
  /* Status version 2: the A9 high index byte is an UP/DOWN hold time in 10 ms. */
  extension.status.version=2U;extension.initialized=true;
}

static uint32_t raw_payload(const CANPacket_t *p) {
  return (uint32_t)p->data[0]|((uint32_t)p->data[1]<<8)|((uint32_t)p->data[2]<<16)|((uint32_t)p->data[3]<<24);
}
static bool packet_valid(const CANPacket_t *p) {
  if(p->fd || p->bus!=0U || p->addr!=0x38AU || p->data_len_code!=4U || p->returned || p->rejected || p->extended)return false;
  uint8_t sum=0;
  for(unsigned i=0;i<10U;i++)sum^=((const uint8_t *)p)[i];
  return sum==0U && p->data[0]==(uint8_t)(p->data[1]^p->data[2]^p->data[3]);
}
static gra_send_status enqueue(void *unused,const CANPacket_t *p,uint8_t destination,bool skip) {
  (void)unused;
  CANPacket_t copy=*p;
  uintptr_t queue=WORD(ORIG_TX_QUEUES+4U*destination);
  uint32_t before=WORD(queue),blocked=WORD(ORIG_TX_BLOCKED);
  original_send(&copy,destination,skip);
  if(WORD(queue)!=before)return GRA_ENQUEUED;
  return WORD(ORIG_TX_BLOCKED)!=blocked?GRA_DENIED_NOT_QUEUED:GRA_QUEUE_FAILED;
}

/* Lead target frame (pq1000_lead variants only): openpilot sends its own frame with this ID to the radar on bus 2.
 * The native one from bus 0 is held back only while openpilot's is fresh (three missed 50 ms frames end that), so the
 * radar never hears two sources and never loses the native frame when openpilot is silent. 0 = off. sign_release.py
 * finds the "LDBK" marker and writes the ID; every other variant keeps 0 and forwards everything. */
#define LEAD_FRESH_US 150000U
typedef struct {uint32_t magic,addr;} lead_block_t;
static const volatile lead_block_t lead_block __attribute__((used,aligned(4),section(".rodata.lead_block")))={0x4B42444CU,0U};

/* Every frame from the host (USB/SPI), instead of the direct call to the original can_send. Only an openpilot lead
 * frame that the unchanged safety let into the radar queue is noted; nothing is altered. */
void exact_icbm_host_send(CANPacket_t *p,uint8_t destination,bool skip) {
  if(destination!=2U || p->extended || lead_block.addr==0U || p->addr!=lead_block.addr) {original_send(p,destination,skip);return;}
  lock_state saved=lock_enter();
  if(enqueue(NULL,p,destination,skip)==GRA_ENQUEUED) {extension.lead_us=MICROSECONDS;extension.lead_fresh=true;}
  lock_exit(saved);
}
static bool native_lead_held(void) {
  if(extension.lead_fresh && MICROSECONDS-extension.lead_us>LEAD_FRESH_US)extension.lead_fresh=false;
  return extension.lead_fresh;
}

/* openpilot longitudinal (safety param 1): the radar must stay in ACC standby, its emergency braking stays alive.
 * It hears the driver's buttons and the engine/brake ACC status, so it engages by itself, drops out and then takes
 * "engine cruise active while I am in standby" for a fault (22.12.2026: 0.43 s after our engagement). Its copies of
 * the native frames are therefore those of an ordinary drive with ACC on but not engaged. The car bus is untouched.
 * The brake status is not masked while the radar itself requests emergency braking or prefill (AWV). */
/* Safety param 3: the radar runs its own ACC next to openpilot (its ACC frames still never reach the car).
 * It hears the driver's buttons. While it is active it sees the real engine and brakes: openpilot's request makes the
 * engine report an active cruise, which the radar waits for (0.42 s, 0.01-0.17 s with the stock ACC). While it is in
 * standby it gets the same view as with param 1, so an engaged openpilot is never a fault for it.
 * When the driver presses the gas openpilot withdraws its request; the stock car shows "overridden" then, so does this.
 * The radar leaves 3 s after a stop: once the car drives again RES is pressed for it, on bus 2 only. */
#define RADAR_STALE_US 100000U
#define REARM_WAIT_US 1000000U
#define REARM_PRESS_US 160000U
#define REARM_PAUSE_US 5000000U
#define REARM_TRIES 3U

static bool radar_is(uint8_t status) {
  return extension.radar_seen && extension.radar_status==status && MICROSECONDS-extension.radar_us<=RADAR_STALE_US;
}

static bool gas_override(void) {
  return extension.engine_cruise==0U && BYTE(ORIG_GAS)!=0U && BYTE(ORIG_CONTROLS)!=0U;
}

static void gra_sum(CANPacket_t *p) {p->data[0]=(uint8_t)(p->data[1]^p->data[2]^p->data[3]);}

static void rearm_radar(CANPacket_t *p) {
  uint32_t now=MICROSECONDS;
  bool buttons=(p->data[1]&0x3EU)!=0U || (p->data[2]&0x03U)!=0U || (p->data[3]&0x0FU)!=0U || (p->data[1]&0x01U)==0U;
  if(p->data[0]!=(uint8_t)(p->data[1]^p->data[2]^p->data[3]))return;
  if(radar_is(1U)) {extension.radar_was_active=true;extension.rearm_tries=0U;extension.rearm_pressing=false;extension.rearm_waiting=false;return;}
  if(!radar_is(2U) || !extension.radar_was_active || buttons || extension.engine_cruise!=1U || BYTE(ORIG_CONTROLS)==0U ||
     BYTE(ORIG_BRAKE)!=0U || BYTE(ORIG_MOVING)==0U || extension.rearm_tries>=REARM_TRIES) {
    extension.rearm_pressing=false;extension.rearm_waiting=false;return;
  }
  if(extension.rearm_pressing) {
    if(now-extension.rearm_us<REARM_PRESS_US) {p->data[2]|=0x02U;gra_sum(p);(void)gra_packet_checksum(p);}
    else {extension.rearm_pressing=false;extension.rearm_waiting=true;extension.rearm_us=now;}
    return;
  }
  if(!extension.rearm_waiting) {extension.rearm_waiting=true;extension.rearm_us=now;return;}
  if(now-extension.rearm_us>=(extension.rearm_tries==0U?REARM_WAIT_US:REARM_PAUSE_US)) {
    extension.rearm_tries++;extension.rearm_waiting=false;extension.rearm_pressing=true;extension.rearm_us=now;
    p->data[2]|=0x02U;gra_sum(p);(void)gra_packet_checksum(p);
  }
}

/* Stock ACC (safety param 0), the driver brakes a car that already stands. The original safety ends openpilot on that
 * press and wants a new engagement, while the engine and the radar keep the cruise active and drive off by themselves
 * when the brake is released. openpilot is therefore allowed again on that release, only if it was allowed when the
 * press began and through the whole press the car stood, the engine kept reporting an active cruise and the frames kept
 * coming. A brake press on the move, a cruise that dropped out or an openpilot that was off change nothing. */
#define STAND_STALE_US 100000U
static void stand_brake_resume(const CANPacket_t *p,bool allowed_before) {
  if(!mode_valid() || BYTE(ORIG_MOVING) || BYTE(ORIG_RELAY) || BYTE(ORIG_RX_INVALID) || BYTE(ORIG_HEARTBEAT_LOST))extension.stand_brake=false;
  if(p->extended || p->returned || p->rejected || p->bus!=0U || p->addr!=0x288U || p->data_len_code!=8U)return;
  uint32_t now=MICROSECONDS;
  uint8_t cruise=(uint8_t)(p->data[2]>>6);
  if(now-extension.stand_us>STAND_STALE_US || (cruise!=1U && cruise!=2U))extension.stand_brake=false;
  extension.stand_us=now;
  if(!mode_valid() || BYTE(ORIG_MOVING) || (cruise!=1U && cruise!=2U))return;
  if((p->data[2]&1U)!=0U) {if(allowed_before && !BYTE(ORIG_CONTROLS))extension.stand_brake=true;}
  else if(extension.stand_brake) {extension.stand_brake=false;BYTE(ORIG_CONTROLS)=1U;}
}

/* Every received frame around the unchanged original safety_rx_hook. */
uint32_t exact_icbm_rx(const CANPacket_t *p) {
  if(!p->extended && !p->returned && !p->rejected && p->data_len_code==8U) {
    if(p->bus==2U && p->addr==0x368U) {
      uint8_t sum=0;
      for(unsigned i=0;i<8U;i++)sum^=p->data[i];
      if(sum==0U) {extension.radar_status=(uint8_t)((p->data[1]>>4)&3U);extension.radar_us=MICROSECONDS;extension.radar_seen=true;}
    } else if(p->bus==0U && p->addr==0x288U) {
      extension.engine_cruise=(uint8_t)(p->data[2]>>6);
    }
  }
  bool allowed_before=BYTE(ORIG_CONTROLS)!=0U;
  uint32_t result=((uint32_t (*)(const CANPacket_t *))(uintptr_t)0x08008E01U)(p);
  stand_brake_resume(p,allowed_before);
  return result;
}

static void long_radar_view(CANPacket_t *p) {
  if(p->fd || p->extended || p->rejected || p->returned)return;
  if(HALF(ORIG_PARAM)==3U) {
    if(p->addr==0x38AU) {
      if(p->data_len_code==4U)rearm_radar(p);
      return;
    }
    if(radar_is(1U)) {
      if(!gas_override() || p->data_len_code!=8U)return;
      if(p->addr==0x288U)p->data[2]=(uint8_t)((p->data[2]&0x3FU)|0x80U);   /* MO2_Sta_GRA 2: overridden by the driver */
      else if(p->addr==0x380U)p->data[4]&=(uint8_t)~0x20U;
      else return;
      (void)gra_packet_checksum(p);
      return;
    }
  }
  if(p->addr==0x38AU && p->data_len_code==4U) {
    if(p->data[0]!=(uint8_t)(p->data[1]^p->data[2]^p->data[3]))return;
    p->data[1]&=(uint8_t)~0x3CU;                     /* GRA_Down/Up_kurz/lang; the main switch and cancel stay */
    p->data[2]&=(uint8_t)~0x03U;                     /* GRA_Neu_Setzen, GRA_Recall */
    p->data[3]&=(uint8_t)~0x03U;                     /* GRA_Tip_Down/Up */
    p->data[0]=(uint8_t)(p->data[1]^p->data[2]^p->data[3]);
  } else if(p->addr==0x288U && p->data_len_code==8U) {
    if((p->data[2]&0xC0U)==0xC0U)return;             /* MO2_Sta_GRA 3: a real engine fault is shown as it is */
    p->data[2]&=0x3FU;
  } else if(p->addr==0x380U && p->data_len_code==8U) {
    p->data[4]|=0x20U;                               /* Motor_3 bit 37: 0 only while the engine follows ACC */
  } else if(p->addr==0x1ACU && p->data_len_code==8U) {
    uint8_t sum=0;
    if(extension.awv_active)return;
    for(unsigned i=0;i<8U;i++)sum^=p->data[i];
    if(sum!=0U)return;
    p->data[0]^=(uint8_t)((p->data[1]&0x10U)^(p->data[5]&0x80U));
    p->data[1]&=(uint8_t)~0x10U;                     /* BR8_Sta_ACC_Anf */
    p->data[5]&=0x7FU;                               /* BR8_StaBrSyst */
  } else {
    return;
  }
  (void)gra_packet_checksum(p);
}

void exact_icbm_forward(CANPacket_t *p,uint8_t destination,bool skip) {
  if(destination==2U && p->bus==0U && !p->extended && lead_block.addr!=0U && p->addr==lead_block.addr && native_lead_held())return;
  if(p->bus==2U && p->addr==0x366U && p->data_len_code==8U && !p->extended)
    extension.awv_active=(p->data[2]&0xC3U)!=0U || (p->data[4]&0x01U)!=0U || (p->data[6]&0x10U)!=0U;
  if(skip && destination==2U && p->bus==0U && HALF(ORIG_MODE)==21U && (HALF(ORIG_PARAM)==1U || HALF(ORIG_PARAM)==3U)) {
    CANPacket_t copy=*p;
    long_radar_view(&copy);
    original_send(&copy,destination,skip);return;
  }
  /* Only this native forwarding call is intercepted. Other traffic passes
   * directly to the unchanged original entry without extension locking. */
  if(!skip || destination!=2U || p->bus!=0U || p->addr!=0x38AU) {original_send(p,destination,skip);return;}
  lock_state saved=lock_enter();
  if(!extension.initialized) {original_send(p,destination,skip);lock_exit(saved);return;}
  uint32_t now=MICROSECONDS;
  refresh(now);
  bool valid=packet_valid(p),sequence=false;
  if(valid) {
    uint32_t raw=raw_payload(p);uint8_t counter=(uint8_t)((raw>>20)&15U);
    sequence=extension.stream_seen && counter==(uint8_t)((extension.native_counter+1U)&15U) &&
      now-extension.native_us>0U && now-extension.native_us<=60000U &&
      original_native_status_valid(now,extension.native_counter);
    extension.native_raw=raw;extension.native_counter=counter;extension.native_us=now;extension.stream_seen=true;
    extension.have_native=sequence;
  } else extension.have_native=false;
  bool was_pressed=extension.core.pressed_outstanding;
  bool fine=extension.core.direction==GRA_SET || extension.core.direction==GRA_RES;
  gra_guards guards={BYTE(ORIG_CONTROLS)!=0U,BYTE(ORIG_BRAKE)!=0U||BYTE(ORIG_BRAKE_PREV)!=0U,
    BYTE(ORIG_GAS)!=0U||BYTE(ORIG_GAS_PREV)!=0U,!BYTE(ORIG_RELAY),!BYTE(ORIG_HEARTBEAT_LOST),
    valid && sequence && mode_valid() && !BYTE(ORIG_RX_INVALID) && (!fine||BYTE(ORIG_MOVING))};
  bool queued=gra_forward(&extension.core,now,p,destination,guards,enqueue,NULL);
  if(extension.status.state==ACCEPTED && !extension.core.active && extension.core.reason!=GRA_CHANGED && extension.core.reason!=GRA_RELEASE) {
    extension.status.state=(was_pressed||extension.core.release_required||extension.wait_return)?ABORTED_PENDING_RELEASE:ABORTED_NO_PRESS;
    extension.status.reason=(uint8_t)extension.core.reason;
  }
  if(queued && was_pressed && !extension.core.pressed_outstanding) {
    extension.expected_release=*p;extension.expected_release.bus=destination;
    extension.expected_release.returned=0U;extension.expected_release.rejected=0U;
    extension.wait_return=true;
    if(extension.status.state==ACCEPTED)extension.status.state=WAIT_RELEASE;
  }
  lock_exit(saved);
}

void exact_icbm_checksum_observe(CANPacket_t *p) {
  original_checksum(p);
  if(p->addr!=0x38AU || !p->returned)return;
  lock_state saved=lock_enter();
  if(extension.initialized && extension.wait_return && p->bus==extension.expected_release.bus &&
     p->data_len_code==4U && !p->extended && !p->rejected) {
    bool match=true;
    for(unsigned i=0;i<4U;i++)if(p->data[i]!=extension.expected_release.data[i])match=false;
    if(match) {
      extension.status.tx_counter=(uint16_t)((p->data[2]>>4)&15U);
      extension.status.state=extension.status.state==ABORTED_PENDING_RELEASE?ABORTED:COMPLETE;
      extension.wait_return=false;
    }
  }
  lock_exit(saved);
}

uint32_t exact_icbm_control(const uint8_t *request,uint8_t *response) {
  lock_state saved=lock_enter();
  if(!extension.initialized) {lock_exit(saved);return 0U;}
  uint32_t now=MICROSECONDS;refresh(now);
  if(request[0]==0xAAU) {
    ext_memcpy(response,&extension.status,sizeof(extension.status));lock_exit(saved);return sizeof(extension.status);
  }
  if(request[0]==0xA9U) {
    uint16_t id=(uint16_t)request[1]|((uint16_t)request[2]<<8);
    uint16_t button=request[3];
    uint32_t hold_us=(uint32_t)request[4]*10000U; /* 0: ordinary short press */
    if(id && button>=1U && button<=4U && (hold_us==0U || button<=2U) && hold_us<=GRA_MAX_HOLD_US && id!=extension.status.request_id &&
       extension.status.state!=ACCEPTED && extension.status.state!=WAIT_RELEASE && extension.status.state!=ABORTED_PENDING_RELEASE) {
      uint16_t expected=extension.status.request_id==UINT16_MAX?1U:(uint16_t)(extension.status.request_id+1U);
      extension.status.request_id=id;extension.status.button=(uint8_t)button;extension.status.reason=0U;
      bool eligible=id==expected && original_guards() && extension.have_native && now-extension.native_us<=60000U &&
        original_native_status_valid(now,extension.native_counter) &&
        !(extension.native_raw&((31U<<9)|(3U<<16)|(15U<<24)|(1U<<14)|(1U<<31))) &&
        (extension.native_raw&(1U<<8)) && (button<3U||BYTE(ORIG_MOVING));
      if(eligible && (hold_us?gra_request_hold(&extension.core,(gra_direction)button,now,hold_us):
                              gra_request(&extension.core,(gra_direction)button,now,300000U,7U)))extension.status.state=ACCEPTED;
      else {extension.status.state=REJECTED;extension.status.reason=id!=expected?1U:2U;}
    }
  }
  lock_exit(saved);return 0U;
}
