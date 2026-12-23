from h import *
z="<?php\nnamespace Z;\nclass Model { function save(){} static function find(){} }\n"
for n,b in {"this":"$this->save();","parent":"parent::save();","static ext":"Model::find();"}.items():
    case(n,{"z.php":z,"u.php":"<?php\nnamespace App;\nuse Illuminate\\Database\\Eloquent\\Model;\nclass U extends Model { function run(){ "+b+" } }\n"},types=("CALLS",))
case("super in module",{"a.rb":"class Base\n  def run; end\nend\nmodule Trace\n  def run\n    super\n  end\nend\nclass Job < Base\n  include Trace\nend\n"},types=("CALLS","CALLS_EXTERNAL"))
