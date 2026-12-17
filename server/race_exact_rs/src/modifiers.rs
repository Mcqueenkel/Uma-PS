//! Ordered Add/Set receiver and separately consumed one-time effects.
#[derive(Clone,Copy,Debug)]
pub enum Operation {Add,Set}
#[derive(Clone,Debug)]
pub struct Modifier {pub index:usize,pub value:f32,pub operation:Operation,pub owner:u64,pub once:bool,pub remaining:Option<f32>}
#[derive(Clone,Default,Debug)]
pub struct Modifiers {
    entries:Vec<Modifier>,
    /// Bit i: an entry with index i (64 and up share bits) may exist. Most lookups find none.
    mask:u64,
}
impl Modifiers {
    pub fn entries(&self)->&[Modifier] {&self.entries}
    fn may_have(&self,index:usize)->bool {self.mask>>(index&63)&1!=0}
    fn remask(&mut self) {self.mask=self.entries.iter().fold(0,|b,m|b|1<<(m.index&63));}
    pub fn add(&mut self,index:usize,value:f32,operation:Operation,owner:u64,once:bool) {
        self.mask|=1<<(index&63);self.entries.push(Modifier{index,value,operation,owner,once,remaining:None});
    }
    /// Additional effects copy the detail's remaining time before its tick decrement.
    pub fn add_timed(&mut self,index:usize,value:f32,operation:Operation,owner:u64,once:bool,remaining:f32) {
        self.mask|=1<<(index&63);self.entries.push(Modifier{index,value,operation,owner,once,remaining:Some(remaining)});
    }
    pub fn update_timed(&mut self,dt:f32) {
        if self.entries.is_empty() {return;}
        self.entries.retain_mut(|m|match &mut m.remaining {
            Some(left) if *left>=0.0=>{*left-=dt;*left>0.0},
            _=>true,
        });
        self.remask();
    }
    pub fn apply(&self,index:usize,mut value:f32)->f32 {
        if !self.may_have(index) {return value;}
        for m in self.entries.iter().filter(|m|m.index==index && !m.once) {
            value=match m.operation {Operation::Add=>value+m.value,Operation::Set=>m.value};
        } value
    }
    pub fn consume(&mut self,index:usize,mut value:f32)->f32 {
        if !self.may_have(index) {return value;}
        for m in self.entries.iter().filter(|m|m.index==index && m.once) {
            value=match m.operation {Operation::Add=>value+m.value,Operation::Set=>m.value};
        }
        self.entries.retain(|m|!(m.index==index && m.once));self.remask();value
    }
    pub fn stop(&mut self,owner:u64) {self.entries.retain(|m|m.owner!=owner || m.remaining.is_some());self.remask();}
    pub fn has(&self,index:usize)->bool {self.may_have(index) && self.entries.iter().any(|m|m.index==index)}
}
