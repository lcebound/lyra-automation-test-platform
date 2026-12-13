#include "LyraNativeBotValidationCommandlet.h"
#include "LyraTestAgentNativeBot.h"
#include "AISystem.h"
#include "BehaviorTree/BehaviorTree.h"
#include "BehaviorTree/Tasks/BTTask_MoveTo.h"
#include "Dom/JsonObject.h"
#include "Misc/FileHelper.h"
#include "Misc/Parse.h"
#include "Serialization/JsonSerializer.h"
#include "Components/BoxComponent.h"
#include "Engine/Engine.h"
#include "Engine/World.h"
#include "EnvironmentQuery/EnvQuery.h"
#include "EnvironmentQuery/EnvQueryManager.h"
#include "EnvironmentQuery/EnvQueryOption.h"
#include "EnvironmentQuery/Generators/EnvQueryGenerator_PerceivedActors.h"
#include "Perception/AIPerceptionComponent.h"
#include "Perception/AIPerceptionSystem.h"
#include "Perception/AISenseConfig.h"
#include "Perception/AISenseConfig_Sight.h"
#include "Perception/AISense_Sight.h"
#include "Perception/AISense_Damage.h"
#include "UObject/UnrealType.h"
#include "UObject/UObjectHash.h"

namespace
{
bool SameProperties(const UObject* A, const UObject* B, FName Except = NAME_None)
{
    if (!A || !B || A->GetClass() != B->GetClass()) return false;
    for (TFieldIterator<FProperty> It(A->GetClass()); It; ++It)
        if (It->GetFName() != Except && !It->Identical_InContainer(A, B)) return false;
    return true;
}

UEnvQuery* FindPerceivedQuery(UBehaviorTree* Tree)
{
    UEnvQuery* Found = nullptr;
    ForEachObjectWithOuter(Tree, [&](UObject* Object)
    {
        if (auto* Query = Cast<UEnvQuery>(Object))
            for (auto* Option : Query->GetOptions())
                if (Option->Generator->IsA<UEnvQueryGenerator_PerceivedActors>()) Found = Query;
    }, EGetObjectsFlags::IncludeNestedObjects);
    return Found;
}

void Inspect(UBTCompositeNode* Node, TArray<FString>& Shape, int32& Moves, int32& Adapters)
{
    Shape.Add(Node->GetClass()->GetName() + TEXT(":") + Node->NodeName + FString::FromInt(Node->Children.Num()));
    for (UBTService* Service : Node->Services)
    {
        Moves += Service->GetClass()->GetName().StartsWith(TEXT("BTS_")) ? 1 : 0;
        Adapters += Service->IsA<ULyraTestAgentBotService>() ? 1 : 0;
    }
    for (const auto& Child : Node->Children)
    {
        for (const UBTDecorator* Decorator : Child.Decorators)
            Shape.Add(TEXT("decorator:") + Decorator->GetClass()->GetPathName());
        if (Child.ChildComposite) Inspect(Child.ChildComposite, Shape, Moves, Adapters);
        else
        {
            Shape.Add(Child.ChildTask->NodeName);
            Moves += Child.ChildTask->IsA<UBTTask_MoveTo>() ? 1 : 0;
            Adapters += Child.ChildTask->IsA<ULyraTestAgentBotMoveTo>() ? 1 : 0;
        }
    }
}

}

ALyraBotPerceptionTestPawn::ALyraBotPerceptionTestPawn()
{
    auto* Box = CreateDefaultSubobject<UBoxComponent>(TEXT("Body"));
    Box->SetBoxExtent(FVector(30, 30, 80));
    Box->SetCollisionEnabled(ECollisionEnabled::QueryOnly);
    Box->SetCollisionResponseToAllChannels(ECR_Ignore);
    Box->SetCollisionResponseToChannel(ECC_Visibility, ECR_Block);
    RootComponent = Box;
}

ULyraNativeBotValidationCommandlet::ULyraNativeBotValidationCommandlet()
{
    IsClient = false; IsServer = false; IsEditor = true; LogToConsole = true;
}

int32 ULyraNativeBotValidationCommandlet::Main(const FString& Params)
{
    TArray<TSharedPtr<FJsonValue>> Results;
    bool Passed = true;
    auto Check = [&](const TCHAR* Name, bool Value)
    {
        Passed &= Value;
        auto Item = MakeShared<FJsonObject>();
        Item->SetStringField(TEXT("name"), Name);
        Item->SetBoolField(TEXT("passed"), Value);
        Results.Add(MakeShared<FJsonValueObject>(Item));
        UE_LOG(LogTemp, Display, TEXT("NativeBot %s: %s"), Name, Value ? TEXT("PASSED") : TEXT("FAILED"));
    };
    auto* Source = LoadObject<UBehaviorTree>(nullptr, ULyraTestAgentNativeBotComponent::NativeTreePath());
    Check(TEXT("native_shooter_tree_available"), Source && Source->RootNode && Source->BlackboardAsset);
    if (!Source || !Source->RootNode || !Source->BlackboardAsset) return 2;
    TArray<FString> Before, After, ClientShape;
    int32 NativeMoves = 0, NativeAdapters = 0, ClientMoves = 0, ClientAdapters = 0;
    Inspect(Source->RootNode, Before, NativeMoves, NativeAdapters);
    FString Error;
    auto* Client = ULyraTestAgentNativeBotComponent::AdaptNativeTree(this, Source, Error);
    auto* Other = ULyraTestAgentNativeBotComponent::AdaptNativeTree(this, Source, Error);
    Check(TEXT("native_tree_cloned"), Client && Other && Client != Source && Other != Client);
    if (!Client || !Other) return 2;
    Inspect(Client->RootNode, ClientShape, ClientMoves, ClientAdapters);
    int32 Unused = 0, AlsoUnused = 0;
    Inspect(Source->RootNode, After, Unused, AlsoUnused);
    Check(TEXT("native_decision_structure_preserved"), Before == ClientShape);
    Check(TEXT("native_assets_unchanged"), Before == After && Unused == NativeMoves && AlsoUnused == 0);
    Check(TEXT("ai_only_services_and_moves_replaced"), NativeMoves > 0 && ClientMoves == 0 && ClientAdapters == NativeMoves);
    Check(TEXT("bots_have_private_tree_nodes"), Client->RootNode != Other->RootNode && Client->RootNode != Source->RootNode);
    Check(TEXT("native_blackboard_reused"), Client->BlackboardAsset == Source->BlackboardAsset);
    auto* NativeQuery = LoadObject<UEnvQuery>(nullptr, TEXT("/ShooterCore/Bot/EQS/EQS_AIPerceptionEnemy.EQS_AIPerceptionEnemy"));
    auto* ClientQuery = FindPerceivedQuery(Client);
    auto* OtherQuery = FindPerceivedQuery(Other);
    Check(TEXT("native_perceived_actors_generator_preserved"), NativeQuery && ClientQuery && OtherQuery
        && NativeQuery->GetOptions().Num() == ClientQuery->GetOptions().Num()
        && SameProperties(NativeQuery->GetOptions()[0]->Generator, ClientQuery->GetOptions()[0]->Generator, TEXT("ListenerContext"))
        && NativeQuery->GetOptions()[0]->Tests.Num() == ClientQuery->GetOptions()[0]->Tests.Num());
    Check(TEXT("perception_queries_are_private"), ClientQuery && OtherQuery && ClientQuery != OtherQuery && ClientQuery != NativeQuery
        && ClientQuery->GetOptions()[0]->Generator != OtherQuery->GetOptions()[0]->Generator);

    const auto* Template = ULyraTestAgentNativeBotComponent::NativePerceptionTemplate();
    Check(TEXT("native_perception_template_available"), Template != nullptr);
    // The world below runs the actual engine sight/damage senses with unchanged native sense configuration.
    auto Init = UWorld::InitializationValues().CreatePhysicsScene(true).ShouldSimulatePhysics(false)
        .EnableTraceCollision(true).CreateNavigation(false).CreateAISystem(true);
    UWorld* World = UWorld::CreateWorld(EWorldType::Game, false, TEXT("NativePerceptionValidation"), nullptr, true,
        ERHIFeatureLevel::Num, &Init);
    GEngine->CreateNewWorldContext(EWorldType::Game).SetCurrentWorld(World);
    World->InitializeActorsForPlay(FURL());
    auto* Player = World->SpawnActor<ALyraBotPerceptionTestPlayer>();
    auto* Body = World->SpawnActor<ALyraBotPerceptionTestPawn>();
    Body->Team = 1;
    Player->Possess(Body);
    Player->SetControlRotation(FRotator::ZeroRotator);
    auto* Driver = NewObject<ULyraTestAgentNativeBotComponent>(Player);
    Driver->RegisterComponent();
    const bool Ready = Driver->BeginPerception(Body);
    Check(TEXT("native_perception_listener_registered"), Ready && Driver->Perception && Driver->Perception->GetListenerId().IsValid());
    if (Ready && Template)
    {
        bool Equivalent = Driver->Perception->GetDominantSense() == Template->GetDominantSense();
        auto Original = Template->GetSensesConfigIterator();
        auto Copied = Driver->Perception->GetSensesConfigIterator();
        for (; Original && Copied; ++Original, ++Copied)
            Equivalent &= *Original != *Copied && SameProperties(*Original, *Copied);
        Equivalent &= !Original && !Copied;
        Check(TEXT("all_native_sense_settings_copied_exactly"), Equivalent);
        auto* Sense = Cast<UAISenseConfig_Sight>(Driver->Perception->GetSenseConfig(UAISense::GetSenseID<UAISense_Sight>()));
        auto* System = UAIPerceptionSystem::GetCurrent(World);
        Check(TEXT("native_sight_available"), Sense && System);
        if (Sense && System)
        {
            UE_LOG(LogTemp, Display, TEXT("Native sight radius=%f lose=%f half_angle=%f age=%f affiliation=%d"),
                Sense->SightRadius, Sense->LoseSightRadius, Sense->PeripheralVisionAngleDegrees, Sense->GetMaxAge(), Sense->DetectionByAffiliation.GetAsFlags());
            const float Range = FMath::Min(1000.f, Sense->SightRadius * 0.4f);
            auto* Enemy = World->SpawnActor<ALyraBotPerceptionTestPawn>(FVector(Range, 0, 0), FRotator::ZeroRotator);
            auto* Friend = World->SpawnActor<ALyraBotPerceptionTestPawn>(FVector(Range, 200, 0), FRotator::ZeroRotator);
            Friend->Team = 1;
            World->BeginPlay();
            World->GetAISystem()->StartPlay();
            World->SetBegunPlay(true);
            auto Advance = [&](int32 Frames = 40)
            {
                for (int32 Frame = 0; Frame < Frames; ++Frame)
                {
                    World->Tick(LEVELTICK_All, 0.05f);
                    System->Tick(0.05f);
                }
            };
            auto Seen = [&](AActor* Actor)
            {
                TArray<AActor*> Actors;
                Driver->Perception->GetCurrentlyPerceivedActors(UAISense_Sight::StaticClass(), Actors);
                return Actors.Contains(Actor);
            };
            Advance();
            Check(TEXT("native_sight_detects_front_enemy"), Seen(Enemy));
            Check(TEXT("native_team_policy_excludes_teammate_without_remote_controller"), !Seen(Friend)
                && Driver->PerceptionListener->GetTeamAttitudeTowards(*Friend) == ETeamAttitude::Friendly);
            // Query through the actual adapter context and unmodified engine PerceivedActors implementation.
            // Only the fixture's actor class differs from LyraCharacter; all native query rules stay intact.
            auto* Fixture = ClientQuery ? DuplicateObject<UEnvQuery>(ClientQuery, this) : nullptr;
            if (Fixture)
                FindFProperty<FClassProperty>(Fixture->GetOptions()[0]->Generator->GetClass(), TEXT("AllowedActorClass"))
                    ->SetObjectPropertyValue_InContainer(Fixture->GetOptions()[0]->Generator, ALyraBotPerceptionTestPawn::StaticClass());
            auto QueryContains = [&](AActor* Actor)
            {
                auto* Manager = UEnvQueryManager::GetCurrent(World);
                auto Result = Manager && Fixture ? Manager->RunInstantQuery(FEnvQueryRequest(Fixture, Body), EEnvQueryRunMode::AllMatching) : nullptr;
                if (Result) for (int32 Index = 0; Index < Result->Items.Num(); ++Index)
                    if (Result->GetItemAsActor(Index) == Actor) return true;
                return false;
            };
            Check(TEXT("native_eqs_reads_client_perception"), QueryContains(Enemy) && !QueryContains(Friend));
            Enemy->Team = 1;
            Enemy->TeamChanged.Broadcast(Enemy, 2, 1);
            Advance();
            Check(TEXT("replicated_team_change_removes_friendly_target"), !Seen(Enemy) && !QueryContains(Enemy));
            Enemy->Team = 2;
            Enemy->TeamChanged.Broadcast(Enemy, 1, 2);
            Advance();
            Check(TEXT("replicated_team_change_reacquires_hostile_target"), Seen(Enemy));
            Enemy->SetActorLocation(FVector(-Range, 0, 0));
            Advance(2);
            Check(TEXT("native_sight_rejects_target_behind_view_cone"), Sense->PeripheralVisionAngleDegrees < 180.f && !Seen(Enemy));
            TArray<AActor*> Remembered;
            Driver->Perception->GetKnownPerceivedActors(UAISense_Sight::StaticClass(), Remembered);
            Check(TEXT("native_memory_retains_lost_target_before_expiry"), Remembered.Contains(Enemy));
            Check(TEXT("native_eqs_excludes_previously_seen_target"), !QueryContains(Enemy));
            Player->SetControlRotation(FRotator(0, 180, 0));
            Advance();
            Check(TEXT("native_sight_follows_player_view_rotation"), Seen(Enemy));
            Player->SetControlRotation(FRotator::ZeroRotator);
            Enemy->SetActorLocation(FVector(FMath::Max(Sense->SightRadius, Sense->LoseSightRadius) * 1.5f, 0, 0));
            Advance();
            Check(TEXT("native_sight_rejects_out_of_range_target"), !Seen(Enemy));
            Enemy->SetActorLocation(FVector(Range, 0, 0));
            auto* Wall = World->SpawnActor<AActor>();
            auto* Box = NewObject<UBoxComponent>(Wall);
            Wall->SetRootComponent(Box);
            Box->SetBoxExtent(FVector(30, 300, 300));
            Box->SetCollisionEnabled(ECollisionEnabled::QueryOnly);
            Box->SetCollisionResponseToAllChannels(ECR_Ignore);
            Box->SetCollisionResponseToChannel(ECC_Visibility, ECR_Block);
            Box->RegisterComponent();
            Wall->SetActorLocation(FVector(Range * .5f, 0, 0));
            Advance();
            Check(TEXT("native_sight_rejects_occluded_target"), !Seen(Enemy));
            Wall->Destroy();
            Advance();
            Check(TEXT("native_sight_reacquires_after_obstacle_removed"), Seen(Enemy));
            Driver->SuspendPerception();
            Check(TEXT("suspended_perception_forgets_old_targets"), !Driver->Perception->IsRegistered() && !Seen(Enemy));
            Player->UnPossess();
            Body->Destroy();
            auto* NewBody = World->SpawnActor<ALyraBotPerceptionTestPawn>();
            NewBody->Team = 1;
            Player->Possess(NewBody);
            Player->SetControlRotation(FRotator::ZeroRotator);
            Check(TEXT("perception_rebinds_after_pawn_replacement"), Driver->BeginPerception(NewBody)
                && Driver->Perception->GetBodyActor() == NewBody && NewBody->GetController() == Player);
            Advance();
            Check(TEXT("native_sight_resumes_after_pawn_replacement"), Seen(Enemy));
            Driver->OnHealthChanged(nullptr, 100.f, 90.f, nullptr);
            Advance();
            TArray<AActor*> DamageActors;
            Driver->Perception->GetCurrentlyPerceivedActors(UAISense_Damage::StaticClass(), DamageActors);
            Check(TEXT("health_replication_does_not_invent_damage_instigator"), DamageActors.IsEmpty());
            Driver->OnHealthChanged(nullptr, 90.f, 80.f, Enemy);
            // Process immediately: the native Damage sense may have a short stimulus expiry.
            World->Tick(LEVELTICK_All, .05f);
            System->Tick(.05f);
            DamageActors.Reset();
            Driver->Perception->GetCurrentlyPerceivedActors(UAISense_Damage::StaticClass(), DamageActors);
            Check(TEXT("native_damage_sense_receives_known_instigator"), DamageActors.Contains(Enemy));
            Driver->Stop();
            Check(TEXT("stopping_sensing_preserves_player_possession"), NewBody->GetController() == Player && Player->GetPawn() == NewBody);
        }
    }
    Driver->DestroyComponent();
    World->EndPlay(EEndPlayReason::Quit);
    World->DestroyWorld(false);
    GEngine->DestroyWorldContext(World);
    auto Report = MakeShared<FJsonObject>();
    Report->SetBoolField(TEXT("passed"), Passed);
    Report->SetArrayField(TEXT("tests"), Results);
    FString Path;
    if (FParse::Value(*Params, TEXT("Report="), Path))
    {
        FString Json;
        FJsonSerializer::Serialize(Report, TJsonWriterFactory<>::Create(&Json));
        if (!FFileHelper::SaveStringToFile(Json, *Path)) return 2;
    }
    return Passed ? 0 : 1;
}
